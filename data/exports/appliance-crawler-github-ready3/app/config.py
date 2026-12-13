from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "crawler.db"
MANUALS_DIR = DATA_DIR / "manuals"
USP_IMAGES_DIR = DATA_DIR / "usp_images"
EXPORTS_DIR = DATA_DIR / "exports"
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

for _d in (DATA_DIR, MANUALS_DIR, USP_IMAGES_DIR, EXPORTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)
