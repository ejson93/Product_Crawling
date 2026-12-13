from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from app.config import DB_PATH, EXPORTS_DIR, MANUALS_DIR

DEFAULT_GDRIVE_ACCOUNT = "ejson93@gmail.com"
DEFAULT_GDRIVE_FOLDER_ID = "1sjPwHlkL98I8pJUP4Rhj4Ml5F-vgoMYM"
DEFAULT_GDRIVE_FOLDER_NAME = "가전제품_크롤링_DB"


def _find_gdrive_cli() -> Optional[str]:
    return "gdrive" if shutil.which("gdrive") else None


def _run_gdrive_cmd(args: list[str], account: str = DEFAULT_GDRIVE_ACCOUNT, timeout: int = 120) -> tuple[bool, str]:
    if not _find_gdrive_cli():
        return False, "gdrive CLI not found on PATH"
    env = os.environ.copy()
    if account:
        env["AGY_ACCOUNT"] = account
    try:
        proc = subprocess.run(
            ["gdrive", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
        )
        out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        return proc.returncode == 0, out.strip()
    except Exception as exc:
        return False, str(exc)


def _list_folder_files_cli(folder_id: str, account: str) -> dict[str, str]:
    """Return {filename: file_id} inside a Google Drive folder using `gdrive readonly ls --json`."""
    ok, out = _run_gdrive_cmd(["readonly", "ls", folder_id, "--json"], account=account)
    if not ok or not out:
        return {}
    try:
        data = json.loads(out)
        items = data if isinstance(data, list) else (data.get("files") or data.get("items") or [])
        return {str(it.get("name") or ""): str(it.get("id") or "") for it in items if it.get("name") and it.get("id")}
    except Exception:
        # Fallback text table parsing
        mapping: dict[str, str] = {}
        for line in out.splitlines():
            m = re.match(r"^([A-Za-z0-9_-]{20,})\s+(.+?)\s{2,}", line.strip())
            if m:
                mapping[m.group(2).strip()] = m.group(1).strip()
        return mapping


def _ensure_subfolder_cli(parent_id: str, folder_name: str, account: str) -> Optional[str]:
    existing = _list_folder_files_cli(parent_id, account)
    if folder_name in existing:
        return existing[folder_name]
    ok, out = _run_gdrive_cmd(["mutate", "mkdir", folder_name, "--parent", parent_id], account=account)
    if not ok:
        return None
    m = re.search(r"ID:\s*([A-Za-z0-9_-]+)", out)
    return m.group(1) if m else None


def _upload_or_update_cli(
    local_path: Path,
    parent_id: str,
    account: str,
    existing_map: Optional[dict[str, str]] = None,
    prefer_update: bool = False,
) -> dict[str, Any]:
    """Upload a file to Google Drive folder (or update in-place when prefer_update=True and file exists)."""
    if not local_path.exists():
        return {"ok": False, "file": local_path.name, "error": "Local file missing"}

    fname = local_path.name
    file_id = (existing_map or {}).get(fname)

    if prefer_update and file_id:
        ok, out = _run_gdrive_cmd(["mutate", "update", file_id, str(local_path)], account=account)
        if ok:
            return {"ok": True, "action": "updated", "file": fname, "id": file_id, "output": out}

    # Upload new file into folder
    ok, out = _run_gdrive_cmd(["mutate", "upload", str(local_path), "--parent", parent_id], account=account)
    if ok:
        m = re.search(r"ID:\s*([A-Za-z0-9_-]+)", out)
        return {
            "ok": True,
            "action": "uploaded",
            "file": fname,
            "id": m.group(1) if m else "",
            "output": out,
        }
    return {"ok": False, "action": "upload", "file": fname, "error": out}


def _upload_via_service_account(
    local_paths: list[Path],
    folder_id: str,
    sa_json_str: str,
) -> list[dict[str, Any]]:
    """Optional fallback for standalone PC / GitHub Actions using Google Service Account JSON."""
    results: list[dict[str, Any]] = []
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
    except Exception as exc:
        return [{"ok": False, "error": f"google-api-python-client not installed: {exc}"}]

    try:
        info = json.loads(sa_json_str) if sa_json_str.strip().startswith("{") else json.loads(Path(sa_json_str).read_text(encoding="utf-8"))
        creds = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/drive"]
        )
        service = build("drive", "v3", credentials=creds)
        for p in local_paths:
            if not p.exists():
                continue
            media = MediaFileUpload(str(p), resumable=True)
            created = (
                service.files()
                .create(body={"name": p.name, "parents": [folder_id]}, media_body=media, fields="id,name")
                .execute()
            )
            results.append({"ok": True, "action": "uploaded", "file": p.name, "id": created.get("id", "")})
    except Exception as exc:
        results.append({"ok": False, "error": str(exc)})
    return results


def sync_crawl_results_to_gdrive(
    *,
    excel_path: Optional[Path] = None,
    manual_paths: Optional[list[Path]] = None,
    include_db: bool = True,
    include_standalone_html: bool = False,
    folder_id: str = DEFAULT_GDRIVE_FOLDER_ID,
    account: str = DEFAULT_GDRIVE_ACCOUNT,
    cleanup_local_after_upload: bool = True,
    prefer_update: bool = False,
) -> dict[str, Any]:
    """
    Sync crawled Excel report, SQLite DB snapshot, optional standalone HTML, and downloaded PDF manuals
    directly to ejson93@gmail.com's Google Drive folder, then optionally delete local temporary copies
    so crawled outputs live in Google Drive rather than piling up on PC.
    """
    target_folder = (folder_id or os.environ.get("GDRIVE_FOLDER_ID") or DEFAULT_GDRIVE_FOLDER_ID).strip()
    target_account = (account or os.environ.get("GDRIVE_ACCOUNT") or DEFAULT_GDRIVE_ACCOUNT).strip()
    sa_json = os.environ.get("GDRIVE_SERVICE_ACCOUNT_JSON", "").strip()

    report: dict[str, Any] = {
        "account": target_account,
        "folder_id": target_folder,
        "folder_url": f"https://drive.google.com/drive/folders/{target_folder}",
        "uploaded": [],
        "errors": [],
        "cleaned_local": [],
    }

    files_to_root: list[tuple[Path, bool]] = []  # (path, allow_delete_after_upload)
    if excel_path and excel_path.exists():
        files_to_root.append((excel_path, True))
    if include_db and DB_PATH.exists():
        # Copy DB snapshot with date/latest name so live SQLite lock is never disturbed
        snap_name = f"crawler_db_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
        db_snap = EXPORTS_DIR / snap_name
        shutil.copy2(DB_PATH, db_snap)
        files_to_root.append((db_snap, True))
    if include_standalone_html:
        st_html = EXPORTS_DIR / "appliance-crawler-standalone.html"
        if st_html.exists():
            files_to_root.append((st_html, False))

    valid_manuals = [Path(p) for p in (manual_paths or []) if p and Path(p).exists()]

    cli = _find_gdrive_cli()
    if cli:
        existing_root = _list_folder_files_cli(target_folder, target_account) if prefer_update else {}
        for fp, can_cleanup in files_to_root:
            res = _upload_or_update_cli(fp, target_folder, target_account, existing_root, prefer_update=prefer_update)
            if res.get("ok"):
                report["uploaded"].append(res)
                if cleanup_local_after_upload and can_cleanup:
                    try:
                        fp.unlink(missing_ok=True)
                        report["cleaned_local"].append(str(fp))
                    except Exception:
                        pass
            else:
                report["errors"].append(res)

        if valid_manuals:
            manuals_folder_id = _ensure_subfolder_cli(target_folder, "manuals", target_account) or target_folder
            for mp in valid_manuals:
                res = _upload_or_update_cli(mp, manuals_folder_id, target_account, prefer_update=False)
                if res.get("ok"):
                    report["uploaded"].append(res)
                    if cleanup_local_after_upload:
                        try:
                            mp.unlink(missing_ok=True)
                            report["cleaned_local"].append(str(mp))
                        except Exception:
                            pass
                else:
                    report["errors"].append(res)
    elif sa_json:
        all_paths = [fp for fp, _ in files_to_root] + valid_manuals
        res_list = _upload_via_service_account(all_paths, target_folder, sa_json)
        for r in res_list:
            if r.get("ok"):
                report["uploaded"].append(r)
            else:
                report["errors"].append(r)
    else:
        report["errors"].append(
            {
                "ok": False,
                "error": (
                    "현재 실행 환경(로컬 셸)에 gdrive CLI 또는 GDRIVE_SERVICE_ACCOUNT_JSON이 설정되어 있지 않습니다. "
                    "Antigravity 환경에서 실행하거나 GDRIVE_SERVICE_ACCOUNT_JSON을 설정하면 자동 업로드됩니다."
                ),
            }
        )

    report["ok"] = len(report["uploaded"]) > 0 and len(report["errors"]) == 0
    return report
