"""一键启动器:本地版 / 网页版 / 停止,打包为 exe 使用。

- 本地版:只监听 127.0.0.1,仅本机访问
- 网页版:在本地服务之外再建立 SSH 反向隧道,生成临时公网地址
- 停止:结束本启动器记录的服务与隧道进程

用法:
  AI编程助手.exe                 交互菜单(双击运行的默认行为)
  AI编程助手.exe local           启动本地版后等待回车
  AI编程助手.exe web             启动网页版后等待回车
  AI编程助手.exe stop            停止已启动的服务与隧道
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

PORT = 8000
LOCAL_URL = f"http://127.0.0.1:{PORT}"


# ---------- 基础工具 ----------

def find_project_root() -> Path:
    """定位项目根目录:先看打包时写入的路径,再从可执行文件位置向上查找。"""
    candidates = [Path(r"c:\Users\18326\PycharmProjects\PythonProject")]
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent)
    else:
        candidates.append(Path(__file__).resolve().parent)
    for base in candidates:
        for parent in [base, *base.parents]:
            if (parent / "src" / "app.py").exists():
                return parent
    raise SystemExit("未找到项目目录(缺少 src/app.py),请把本程序放在项目根目录下")


def python_exe(root: Path) -> str:
    """优先使用项目虚拟环境,保证依赖完整。"""
    venv = root / ".venv" / "Scripts" / "python.exe"
    if venv.exists():
        return str(venv)
    return shutil.which("python") or "python"


def state_file() -> Path:
    """状态文件放在项目 logs 目录,避免受系统目录权限限制。"""
    return find_project_root() / "logs" / "launcher_state.json"


def load_state() -> dict:
    try:
        return json.loads(state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(data: dict) -> None:
    try:
        path = state_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        print(f"[警告] 状态文件写入失败: {e}")


def clear_state() -> None:
    try:
        state_file().unlink()
    except OSError:
        pass


def process_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True, timeout=10,
        ).stdout
        return str(pid) in out
    except (OSError, subprocess.SubprocessError):
        return False


def kill_tree(pid: int | None) -> None:
    if not pid:
        return
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def port_open(host: str = "127.0.0.1", port: int = PORT) -> bool:
    import socket
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def wait_health(timeout: float = 20) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{LOCAL_URL}/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(0.5)
    return False


def open_browser(url: str) -> None:
    """打开浏览器;设置 AICA_NO_BROWSER=1 时只打印地址(便于无人值守启动)。"""
    if os.environ.get("AICA_NO_BROWSER"):
        print(f"访问地址: {url}")
        return
    webbrowser.open(url)


def wait_public(url: str, timeout: float = 20) -> bool:
    """等待公网地址真正可访问:新建的 quick tunnel 需要几秒注册,过早打开会看到 530。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=3) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(1)
    return False


# ---------- 启动 / 停止 ----------

def start_server(root: Path) -> subprocess.Popen:
    log_dir = root / "logs"
    log_dir.mkdir(exist_ok=True)
    log_file = open(log_dir / "server.log", "a", encoding="utf-8")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.Popen(
        [python_exe(root), "-m", "uvicorn", "src.app:app",
         "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=str(root), stdout=log_file, stderr=subprocess.STDOUT,
        creationflags=flags,
    )
    return proc


def start_local() -> bool:
    state = load_state()
    if process_alive(state.get("server_pid")) and port_open():
        print(f"本地服务已在运行: {LOCAL_URL}")
        open_browser(LOCAL_URL)
        return True
    if port_open():
        print(f"[失败] 端口 {PORT} 已被其他程序占用,请先释放或选择「停止」")
        return False

    root = find_project_root()
    print("正在启动本地服务 …")
    server = start_server(root)
    if not wait_health():
        kill_tree(server.pid)
        print("[失败] 服务启动超时,请查看 logs/server.log")
        return False

    save_state({"server_pid": server.pid, "ssh_pid": None, "url": LOCAL_URL, "mode": "local"})
    print(f"本地版已启动: {LOCAL_URL}")
    open_browser(LOCAL_URL)
    return True


_TUNNEL_URL = re.compile(r"https://[a-z0-9-]+\.(?:trycloudflare\.com|lhr\.life)")


def _wait_tunnel_url(proc: subprocess.Popen, timeout: float) -> str:
    """从隧道进程输出中解析公网地址,超时或进程退出时返回空串。"""
    holder: dict[str, str] = {}

    def read_output() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            if "url" not in holder:
                m = _TUNNEL_URL.search(line)
                if m:
                    holder["url"] = m.group(0)

    threading.Thread(target=read_output, daemon=True).start()

    deadline = time.time() + timeout
    while time.time() < deadline and "url" not in holder:
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    return holder.get("url", "")


def start_tunnel(root: Path) -> tuple[subprocess.Popen | None, str]:
    """建立公网隧道:优先 cloudflared(QUIC 直连,加载更快更稳),失败再回退 SSH。"""
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

    cf = root / "tools" / "cloudflared.exe"
    if not cf.exists() and shutil.which("cloudflared"):
        cf = Path(shutil.which("cloudflared"))
    if cf.exists():
        print("正在建立公网隧道(Cloudflare)…")
        proc = subprocess.Popen(
            [str(cf), "tunnel", "--url", LOCAL_URL, "--no-autoupdate"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, creationflags=flags,
        )
        url = _wait_tunnel_url(proc, 40)
        if url:
            return proc, url
        kill_tree(proc.pid)

    ssh = shutil.which("ssh")
    if not ssh:
        print("[失败] 未找到可用的隧道工具(cloudflared 或 ssh)")
        return None, ""
    print("正在建立公网隧道(SSH)…")
    proc = subprocess.Popen(
        [ssh,
         "-o", "StrictHostKeyChecking=accept-new",
         "-o", "ServerAliveInterval=30",
         "-o", "ExitOnForwardFailure=yes",
         "-R", f"80:127.0.0.1:{PORT}", "nokey@localhost.run"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1, creationflags=flags,
    )
    url = _wait_tunnel_url(proc, 40)
    if url:
        return proc, url
    kill_tree(proc.pid)
    return None, ""


def start_web() -> bool:
    state = load_state()
    tunnel_pid = state.get("tunnel_pid") or state.get("ssh_pid")
    if process_alive(tunnel_pid) and process_alive(state.get("server_pid")):
        url = state.get("url") or ""
        print(f"网页版已在运行: {url or '(地址未知)'}")
        if url:
            open_browser(url)
        return True

    if not start_local():
        return False
    state = load_state()

    print("正在建立公网隧道 …")
    proc, url = start_tunnel(find_project_root())
    if not url:
        print("[失败] 公网隧道建立失败,请检查网络或改用「本地版」")
        stop_all(quiet=True)
        return False

    state.update({"tunnel_pid": proc.pid, "ssh_pid": None, "url": url, "mode": "web"})
    save_state(state)
    print(f"网页版已启动: {url}")
    if wait_public(url):
        print("公网地址已可访问")
    else:
        print("[提示] 公网地址注册较慢,若打开后报 530 请稍等几秒刷新")
    print("提示:该地址为临时域名,隧道重启后会变化;完全公开,注意 API 额度")
    open_browser(url)
    return True


def stop_all(quiet: bool = False) -> None:
    state = load_state()
    tunnel_pid = state.get("tunnel_pid") or state.get("ssh_pid")
    server_pid = state.get("server_pid")
    if not quiet:
        print("正在停止服务 …")
    kill_tree(tunnel_pid)
    kill_tree(server_pid)
    clear_state()
    deadline = time.time() + 8
    while time.time() < deadline and port_open():
        time.sleep(0.3)
    if not quiet:
        print("已停止。" if not port_open() else f"[警告] 端口 {PORT} 仍被占用")


def status_text() -> str:
    state = load_state()
    tunnel_pid = state.get("tunnel_pid") or state.get("ssh_pid")
    if tunnel_pid and process_alive(tunnel_pid) and port_open():
        return f"运行中(网页版): {state.get('url', '')}"
    if state.get("server_pid") and process_alive(state["server_pid"]) and port_open():
        return f"运行中(本地版): {LOCAL_URL}"
    return "未运行"


# ---------- 交互与入口 ----------

MENU = """
==============================================
 AI 编程助手 · 启动器
----------------------------------------------
 1  启动本地版(仅本机访问)
 2  启动网页版(生成临时公网地址)
 3  停止当前服务
 0  退出
=============================================="""


def interactive() -> None:
    state = load_state()
    if port_open() and not process_alive(state.get("server_pid")):
        print(f"[提示] 端口 {PORT} 已被占用,可能是手动启动的服务。选择 3 停止时仅能处理启动器自己启动的进程。")
    while True:
        print(MENU)
        print(f" 当前状态: {status_text()}")
        choice = input(" 请选择: ").strip()
        if choice == "1":
            start_local()
        elif choice == "2":
            start_web()
        elif choice == "3":
            stop_all()
        elif choice == "0":
            stop_all()
            return
        else:
            print("无效选项,请重新输入")


def mode_from_filename() -> str:
    """按文件名区分版本:含「本地版」直接启动本地,含「网页版」直接启动公网。"""
    stem = Path(sys.executable).stem if getattr(sys, "frozen", False) else Path(__file__).stem
    if "本地版" in stem:
        return "local"
    if "网页版" in stem:
        return "web"
    return ""


def main() -> None:
    mode = sys.argv[1].lower() if len(sys.argv) > 1 else mode_from_filename()
    if mode == "stop":
        stop_all()
        return
    if mode in ("local", "web"):
        ok = start_local() if mode == "local" else start_web()
        if ok:
            try:
                input("\n按回车关闭服务 …")
            except EOFError:
                # 无交互终端(由脚本/快捷方式调用)时保持服务运行,用 stop 参数停止
                print("\n未检测到交互输入,服务保持运行;执行「AI编程助手.exe stop」可停止")
                while True:
                    time.sleep(1)
            stop_all()
        return
    try:
        interactive()
    except (KeyboardInterrupt, EOFError):
        print()
        stop_all()


if __name__ == "__main__":
    main()
