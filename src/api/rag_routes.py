"""RAG API 路由:知识库管理、检索、文件上传。"""
import asyncio
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile, File

from src.api.schemas import RagRetrieveRequest, RagRetrieveResponse, RagUploadResponse
from src.services import knowledge_base as kb
from src.services import retriever_service

router = APIRouter(prefix="/rag", tags=["rag"])

# 上传文件大小上限(1MB,知识库文档足够)
MAX_UPLOAD_BYTES = 1024 * 1024


def _decode_text(content: bytes) -> str:
    """按 BOM / UTF-8 / GB18030 依次解码。

    原实现用 errors="replace" 解码 UTF-8,Windows 上常见的 GBK 或带 BOM 文件
    会被静默替换成大量乱码并写入知识库;这里改为严格解码 + GBK 回退。
    """
    if content[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return content.decode("utf-16")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError("utf-8", content, 0, len(content), "无法识别的文件编码")


def _add_document_and_reload(source: str, text: str) -> list:
    """写盘 + 全量重建索引。放到线程池执行,避免阻塞事件循环。"""
    chunks = kb.add_document(source, text)
    retriever_service.reload()
    return chunks


def _remove_document_and_reload(source: str) -> bool:
    """删除文件 + 全量重建索引。放到线程池执行,避免阻塞事件循环。"""
    removed = kb.remove_document(source)
    if removed:
        retriever_service.reload()
    return removed


@router.get("/sources")
async def list_sources():
    """返回知识库中所有文档的概要。"""
    sources = kb.list_sources()
    # 片段数直接取全局索引,避免每次请求都重新切分全文(上传大文档后尤其明显)
    ret = retriever_service.get()
    chunk_count: dict[str, int] = {}
    for c in ret.chunks:
        chunk_count[c.source] = chunk_count.get(c.source, 0) + 1
    for s in sources:
        s["chunk_count"] = chunk_count.get(s["source"], 0)
    return {
        "sources": sources,
        "total_sources": len(sources),
        "total_chunks": len(ret),
        "total_chars": sum(s["char_count"] for s in sources),
    }


@router.get("/sources/{source}/chunks")
async def source_chunks(source: str):
    """返回某文档的全部片段,供知识库列表点击查看详情。"""
    chunks = [c for c in retriever_service.get().chunks if c.source == source]
    if not chunks:
        raise HTTPException(status_code=404, detail="文档不存在")
    return {
        "source": source,
        "total": len(chunks),
        "chars": sum(c.char_count for c in chunks),
        "chunks": [
            {
                "chunk_id": c.chunk_id,
                "section": c.section,
                "char_count": c.char_count,
                "content": c.content,
            }
            for c in chunks
        ],
    }


@router.delete("/sources/{source}")
async def delete_source(source: str):
    """删除一篇上传的文档并重建索引。内置文档返回 403,不存在返回 404。"""
    if source in kb.BUILTIN_DOCS:
        raise HTTPException(status_code=403, detail="内置文档不可删除")
    removed = await asyncio.to_thread(_remove_document_and_reload, source)
    if not removed:
        raise HTTPException(status_code=404, detail="文档不存在")
    stats = retriever_service.stats()
    return {
        "deleted": source,
        "total_sources": stats["sources"],
        "total_chunks": stats["total_chunks"],
    }


@router.post("/retrieve", response_model=RagRetrieveResponse)
async def retrieve(req: RagRetrieveRequest):
    """执行关键词检索,返回 top_k 片段。"""
    t0 = time.perf_counter()
    ret = retriever_service.get()
    results = ret.search(req.query, top_k=req.top_k)
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return RagRetrieveResponse(
        query=req.query,
        results=[
            {
                "chunk_id": rc.chunk.chunk_id,
                "source": rc.chunk.source,
                "section": rc.chunk.section,
                "char_count": rc.chunk.char_count,
                "score": rc.score,
                "matched_terms": rc.matched_terms,
                "content": rc.chunk.content,
                "elapsed_ms": elapsed_ms,
            }
            for rc in results
        ],
        total_chunks=len(ret),
    )


@router.post("/upload", response_model=RagUploadResponse)
async def upload_document(file: UploadFile = File(...)):
    """上传 .md / .txt 文件,追加到知识库并重建索引。"""
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".md", ".txt"):
        raise HTTPException(status_code=400, detail="仅支持 .md / .txt 文件")

    try:
        content = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=400, detail="文件过大,最大支持 1MB")
        text = _decode_text(content)
    except HTTPException:
        raise
    except UnicodeDecodeError:
        raise HTTPException(
            status_code=400,
            detail="文件编码无法识别,请另存为 UTF-8 / GBK / UTF-16 后重试",
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"文件读取失败: {e}")

    if not text.strip():
        raise HTTPException(status_code=400, detail="文件内容为空")

    raw_name = file.filename or ""
    # 显式拒绝路径穿越尝试;其余情况取纯文件名(部分浏览器会带 C:\fakepath\ 前缀)
    if ".." in raw_name:
        raise HTTPException(status_code=400, detail="文档名不合法:不允许包含 '..'")
    base = raw_name.replace("\\", "/").rsplit("/", 1)[-1] or "upload"
    raw_stem = base.rsplit(".", 1)[0] if "." in base else base
    try:
        source = kb.normalize_source_name(raw_stem or "upload")
    except kb.InvalidSourceName as e:
        raise HTTPException(status_code=400, detail=str(e))
    replaced = kb.has_uploaded_document(source)
    new_chunks = await asyncio.to_thread(_add_document_and_reload, source, text)
    stats = retriever_service.stats()
    return RagUploadResponse(
        source=source,
        new_chunks=len(new_chunks),
        total_sources=stats["sources"],
        total_chunks=stats["total_chunks"],
        replaced=replaced,
    )
