"""Quick local check: run the invoice pipeline on one image and print fields.

Handy for testing invoice label changes (src/processors/invoice.py) without
rebuilding the exe:

    .venv\\Scripts\\python.exe scripts\\check_invoice.py <image-path>

Fields print in UTF-8; on a classic cmd console run `chcp 65001` first if the
Chinese shows garbled (Windows Terminal works out of the box).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 2:
        print("usage: python scripts/check_invoice.py <image-path>")
        return 1
    path = sys.argv[1]
    if not Path(path).exists():
        print(f"file not found: {path}")
        return 1

    from src.ocr.engine import get_engine
    from src.utils.preprocess import preprocess_document
    from src.processors.invoice import InvoiceProcessor

    pre = preprocess_document(path)
    if pre.error:
        print("preprocess error:", pre.error)
        return 1
    result = InvoiceProcessor().process(get_engine().recognize(pre.image))
    print("fields:", result.fields)
    print("missing:", result.missing)
    return 0


if __name__ == "__main__":
    sys.exit(main())
