from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

import httpx
from PIL import Image

from app.config import USP_IMAGES_DIR
from app.crawlers.base import USPItem
from app.database import get_cached_ocr_map, save_cached_ocr_batch

OCR_SCRIPT_PATH = Path(__file__).resolve().parent / "ocr_worker.ps1"

# Filter out obvious tiny icons / legal badges / UI chrome
_NOISE_PATTERNS = [
    r"^\s*$",
    r"^(닫기|이전|다음|더보기|재생|일시정지|확대|축소|공유하기)$",
    r"^[\d\s\W]{1,3}$",
]


def _clean_ocr_text(raw: str) -> str:
    if not raw:
        return ""
    lines: list[str] = []
    seen: set[str] = set()
    for line in raw.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if not line or len(line) < 2:
            continue
        if any(re.match(p, line) for p in _NOISE_PATTERNS):
            continue
        if line not in seen:
            seen.add(line)
            lines.append(line)
    return "\n".join(lines)


def _split_title_and_desc(text: str, fallback_title: str = "") -> tuple[str, str]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return fallback_title, ""
    if len(lines) == 1:
        if fallback_title and fallback_title != lines[0]:
            return fallback_title, lines[0]
        return lines[0][:80], lines[0]
    title = lines[0][:100]
    desc = "\n".join(lines[1:])
    if fallback_title and len(fallback_title) >= 3 and fallback_title not in title:
        title = f"{fallback_title} - {title}"[:120]
    return title, desc


def _prepare_slices_for_ocr(img_path: Path, temp_dir: Path) -> list[Path]:
    """Convert WebP/AVIF/PNG/JPG to RGB PNG and slice tall detail images so OCR is accurate."""
    slices: list[Path] = []
    try:
        with Image.open(img_path) as im:
            w, h = im.size
            # Skip tiny icons / decorative graphics
            if w < 150 or h < 80:
                return []
            rgb = im.convert("RGB")
            # Resize if very wide
            max_w = 2200
            if w > max_w:
                ratio = max_w / w
                rgb = rgb.resize((max_w, int(h * ratio)), Image.Resampling.LANCZOS)
                w, h = rgb.size

            slice_h = 1800
            overlap = 120
            if h <= slice_h + 300:
                out = temp_dir / f"{img_path.stem}_s0.png"
                rgb.save(out, format="PNG")
                slices.append(out)
            else:
                y = 0
                idx = 0
                while y < h and idx < 15:
                    bottom = min(h, y + slice_h)
                    crop = rgb.crop((0, y, w, bottom))
                    out = temp_dir / f"{img_path.stem}_s{idx}.png"
                    crop.save(out, format="PNG")
                    slices.append(out)
                    if bottom >= h:
                        break
                    y += slice_h - overlap
                    idx += 1
    except Exception:
        return []
    return slices


def _run_tesseract_ocr_batch(image_paths: list[Path]) -> dict[str, str]:
    """Linux/macOS fallback OCR using tesseract (e.g. inside GitHub Actions with tesseract-ocr-kor)."""
    tess = shutil.which("tesseract")
    if not tess or not image_paths:
        return {}
    out: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="tess_slices_") as tmp:
        tmp_dir = Path(tmp)
        for orig in image_paths:
            slices = _prepare_slices_for_ocr(orig, tmp_dir)[:6]
            texts: list[str] = []
            for s in slices:
                try:
                    proc = subprocess.run(
                        [tess, str(s), "stdout", "-l", "kor+eng", "--psm", "6"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=15,
                    )
                    if proc.returncode == 0 and proc.stdout.strip():
                        texts.append(proc.stdout.strip())
                except Exception:
                    continue
            if texts:
                out[str(orig)] = _clean_ocr_text("\n".join(texts))
    return out


def run_windows_ocr_batch(image_paths: list[Path]) -> dict[str, str]:
    """Run local Korean/English OCR: Windows native WinRT OCR on Windows, Tesseract on Linux/macOS."""
    if not image_paths:
        return {}
    if platform.system().lower() != "windows":
        return _run_tesseract_ocr_batch(image_paths)
    if not OCR_SCRIPT_PATH.exists():
        return _run_tesseract_ocr_batch(image_paths)

    with tempfile.TemporaryDirectory(prefix="ocr_slices_") as tmp:
        tmp_dir = Path(tmp)
        slice_to_orig: dict[str, Path] = {}
        all_slices: list[str] = []

        for orig in image_paths:
            slices = _prepare_slices_for_ocr(orig, tmp_dir)
            for s in slices:
                s_str = str(s)
                slice_to_orig[s_str] = orig
                all_slices.append(s_str)

        if not all_slices:
            return {}

        json_in = tmp_dir / "inputs.json"
        json_in.write_text(json.dumps(all_slices, ensure_ascii=False), encoding="utf-8")

        try:
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(OCR_SCRIPT_PATH),
                    "-InputJsonPath",
                    str(json_in),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                return {}
            # Find JSON object in stdout
            stdout = proc.stdout.strip()
            start = stdout.find("{")
            if start == -1:
                return {}
            slice_results: dict[str, str] = json.loads(stdout[start:])
        except Exception:
            return {}

        merged: dict[str, list[str]] = {}
        for s_str in all_slices:
            orig_key = str(slice_to_orig[s_str])
            txt = (slice_results.get(s_str) or "").strip()
            if txt:
                merged.setdefault(orig_key, []).append(txt)

        return {k: _clean_ocr_text("\n".join(v)) for k, v in merged.items()}


def _analyze_with_gemini_sync(image_paths: list[Path], model_name: str, api_key: str) -> list[dict]:
    """Optional high-accuracy Gemini Vision USP extraction when user supplies an API key."""
    try:
        from google import genai
        from google.genai import types
    except Exception:
        return []

    if not api_key or not image_paths:
        return []

    client = genai.Client(api_key=api_key)
    results: list[dict] = []

    # Process in small batches of up to 5 images per call
    for i in range(0, len(image_paths), 5):
        batch = image_paths[i : i + 5]
        parts: list = [
            (
                f"제품명: {model_name}\n"
                "아래 가전제품 상세페이지(PDP) USP 이미지들에서 소개하는 모든 제품 기능과 특장점(USP)을 빠짐없이 추출해줘.\n"
                "반드시 JSON 배열로만 응답해: "
                '[{"feature_title": "기능명", "feature_description": "상세 설명(수치, 기술명, 장점 포함)", "image_index": 0}]\n'
                "텍스트가 없거나 단순 배경/아이콘 이미지는 제외해."
            )
        ]
        for idx, p in enumerate(batch):
            try:
                data = p.read_bytes()
                ext = p.suffix.lower()
                mime = "image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg")
                parts.append(f"[이미지 {idx}]")
                parts.append(types.Part.from_bytes(data=data, mime_type=mime))
            except Exception:
                continue

        try:
            resp = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=parts,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.1,
                ),
            )
            parsed = json.loads(resp.text or "[]")
            if isinstance(parsed, list):
                for item in parsed:
                    img_idx = int(item.get("image_index", 0))
                    img_path = batch[img_idx] if 0 <= img_idx < len(batch) else batch[0]
                    results.append(
                        {
                            "feature_title": str(item.get("feature_title", "")).strip(),
                            "feature_description": str(item.get("feature_description", "")).strip(),
                            "local_path": str(img_path),
                        }
                    )
        except Exception:
            continue

    return results


async def extract_usps_from_images(
    image_entries: list[dict[str, str]],
    *,
    manufacturer: str,
    model_code: str,
    model_name: str,
    http_client: httpx.AsyncClient,
    gemini_api_key: str = "",
    max_images: int = 25,
) -> list[USPItem]:
    """
    Download PDP USP images and extract all product features via Windows Korean OCR
    (plus optional Gemini Vision API if api_key is provided).
    image_entries: list of {"url": ..., "alt": ...}
    """
    if not image_entries:
        return []

    safe_code = re.sub(r"[^A-Za-z0-9._-]", "_", model_code)
    # Shared image cache dir per manufacturer so identical USP images across sizes are stored once
    img_dir = USP_IMAGES_DIR / manufacturer / "_shared"
    img_dir.mkdir(parents=True, exist_ok=True)

    # Deduplicate candidate URLs up to max_images
    dedup_entries: list[tuple[str, str]] = []
    seen_urls: set[str] = set()
    for entry in image_entries:
        if len(dedup_entries) >= max_images:
            break
        url = (entry.get("url") or "").strip()
        alt = (entry.get("alt") or "").strip()
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        dedup_entries.append((url, alt))

    if not dedup_entries:
        return []

    api_key = (gemini_api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
    cached_ocr = {} if api_key else get_cached_ocr_map([u for u, _ in dedup_entries])

    to_download: list[tuple[str, str]] = [
        (u, alt) for u, alt in dedup_entries if api_key or (u not in cached_ocr)
    ]

    downloaded: list[tuple[Path, str, str]] = []  # (local_path, url, alt)
    for url, alt in to_download:
        ext = ".jpg"
        lower = url.lower().split("?")[0]
        for cand in (".png", ".webp", ".jpeg", ".jpg"):
            if lower.endswith(cand):
                ext = cand
                break
        fname = hashlib.md5(url.encode("utf-8")).hexdigest()[:16] + ext
        local_path = img_dir / fname

        if not local_path.exists() or local_path.stat().st_size == 0:
            try:
                resp = await http_client.get(url, timeout=10.0, follow_redirects=True)
                if resp.status_code != 200 or len(resp.content) < 4000:
                    if not api_key:
                        save_cached_ocr_batch([(url, "", "")])
                    continue
                ctype = resp.headers.get("content-type", "").lower()
                if "image" not in ctype and not any(lower.endswith(x) for x in (".jpg", ".jpeg", ".png", ".webp")):
                    if not api_key:
                        save_cached_ocr_batch([(url, "", "")])
                    continue
                local_path.write_bytes(resp.content)
            except Exception:
                continue

        downloaded.append((local_path, url, alt))

    # Option A: Gemini Vision AI if user provided API key
    if api_key and downloaded:
        path_to_meta = {str(p): (url, alt) for p, url, alt in downloaded}
        paths = [p for p, _, _ in downloaded]
        ai_items = await asyncio.to_thread(_analyze_with_gemini_sync, paths, model_name or model_code, api_key)
        if ai_items:
            usps: list[USPItem] = []
            for item in ai_items:
                lp = item["local_path"]
                url, _ = path_to_meta.get(lp, ("", ""))
                if item["feature_title"] or item["feature_description"]:
                    usps.append(
                        USPItem(
                            usp_type="image_ai",
                            feature_title=item["feature_title"],
                            feature_description=item["feature_description"],
                            image_url=url,
                            local_image_path=lp,
                        )
                    )
            if usps:
                return usps

    # Option B (Default / Offline): Windows Native Korean+English OCR with URL cache
    new_ocr_map: dict[str, str] = {}
    if downloaded:
        paths = [p for p, _, _ in downloaded]
        new_ocr_map = await asyncio.to_thread(run_windows_ocr_batch, paths)
        to_cache = []
        for p, url, _ in downloaded:
            txt = new_ocr_map.get(str(p), "")
            to_cache.append((url, txt, str(p)))
            cached_ocr[url] = (txt, str(p))
        save_cached_ocr_batch(to_cache)

    _feature_alt_keywords = (
        "ai", "프로세서", "인증", "hz", "hdr", "dolby", "돌비", "atmos", "애트모스",
        "webos", "thinq", "부스터", "업스케일", "화질", "사운드", "스피커", "게이밍",
        "g-sync", "freesync", "vrr", "allm", "디밍", "블랙", "컬러", "리모컨",
        "기능", "성능", "모드", "기술", "효율", "절전", "센서", "살균", "필터", "스팀",
        "모터", "인버터", "와이파이", "wi-fi", "블루투스", "지원", "%", "w ", "db",
    )
    usps = []
    for url, alt in dedup_entries:
        ocr_text, lp = cached_ocr.get(url, ("", ""))
        if ocr_text and len(ocr_text.strip()) >= 6:
            combined = ocr_text
            fb_title = alt if (alt and any(k in alt.lower() for k in _feature_alt_keywords)) else ""
        elif alt and len(alt.strip()) >= 12 and any(k in alt.lower() for k in _feature_alt_keywords):
            combined = alt
            fb_title = ""
        else:
            continue
        title, desc = _split_title_and_desc(combined, fallback_title=fb_title)
        usps.append(
            USPItem(
                usp_type="image_ocr",
                feature_title=title,
                feature_description=desc or combined,
                image_url=url,
                local_image_path=lp,
                raw_ocr_text=ocr_text,
            )
        )
    return usps
