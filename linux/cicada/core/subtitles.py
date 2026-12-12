from __future__ import annotations


def displayed(src: str, dst: str | None, mode: str) -> tuple:
    if mode == "original":
        return "", src
    translated = bool(dst) and dst != src
    if mode == "translation":
        return "", dst if translated else src
    return (src, dst) if translated else ("", src)
