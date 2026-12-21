"""Reading a large request body: gzip-compressed or not, and never more than a limit once
uncompressed, however small it arrives."""

import zlib

from fastapi import HTTPException, Request


async def read(request: Request, *, limit: int) -> bytes:
    """The request's body, uncompressed. Refused with 413 past `limit` bytes uncompressed,
    without reading the rest; 415 for a `Content-Encoding` other than gzip; 400 when it is
    not the gzip it says it is."""
    encoding = request.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in ("identity", "gzip"):
        raise HTTPException(
            status_code=415,
            detail=f"Content-Encoding {encoding} is not accepted: send gzip, or none",
            headers={"Accept-Encoding": "gzip"},
        )
    gunzip = zlib.decompressobj(wbits=zlib.MAX_WBITS | 16) if encoding == "gzip" else None
    body = bytearray()
    async for chunk in request.stream():
        if gunzip is not None:
            try:
                # At most one byte past the limit, so a small body cannot expand without end
                chunk = gunzip.decompress(chunk, limit + 1 - len(body))
            except zlib.error as error:
                raise _not_gzip() from error
            if gunzip.unused_data:
                raise _not_gzip()  # something follows the compressed data
        body += chunk
        if len(body) > limit:
            raise HTTPException(
                status_code=413,
                detail=f"The body is over {limit // (1024 * 1024)} MB uncompressed",
            )
    if gunzip is not None and not gunzip.eof:
        raise _not_gzip()  # cut short
    return bytes(body)


def _not_gzip() -> HTTPException:
    return HTTPException(status_code=400, detail="The body is not valid gzip")
