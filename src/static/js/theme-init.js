// 主题预初始化:在 CSS 应用前读取 cookie 设置,避免首屏闪烁。
// 单独成文件是为了让 CSP(script-src 'self')可以禁止内联脚本。
(function () {
    var m = document.cookie.match(/(?:^|;\s*)theme=(dark|light)/);
    var t = m ? m[1] : "dark";
    document.documentElement.setAttribute("data-app-theme", t);
})();
