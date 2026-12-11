"""
make_pdf.py — Turn README.md into a print-ready page (11 pt, compact) for the
3-page design document.
Owner: Zidan

    python tools/make_pdf.py
Then open docs/design.html in Chrome -> Ctrl+P (Cmd+P) -> "Save as PDF"
-> save as docs/design.pdf, check it is at most 3 pages, and commit it.
"""
from pathlib import Path

import markdown   # pip install markdown

ROOT = Path(__file__).resolve().parent.parent
CSS = """@page { size: A4; margin: 1.5cm } body { font: 11pt/1.2 Arial, sans-serif }
h1 { font-size: 15pt; margin: 0 0 6px } h2 { font-size: 12.5pt; margin: 7px 0 3px }
ul { margin: 2px 0; padding-left: 18px } li { margin: 0 } p { margin: 3px 0 }
table { border-collapse: collapse; font-size: 11pt; margin: 3px 0 }
td, th { border: 1px solid #999; padding: 1px 5px } code { font-size: 11pt }"""

html = markdown.markdown((ROOT / "README.md").read_text(encoding="utf-8"),
                         extensions=["tables", "fenced_code"])
out = ROOT / "docs" / "design.html"
out.parent.mkdir(exist_ok=True)
out.write_text(f"<!doctype html><html><head><meta charset='utf-8'><title>Design document</title>"
               f"<style>{CSS}</style></head><body>{html}</body></html>", encoding="utf-8")
print(f"Written {out}  -> open it in Chrome and print to PDF")
