"""
PDF Catalogue Image Extractor
==============================
A production-ready tool to extract, categorize, and rename images
from PDF catalogue files. Supports GUI (Tkinter) and CLI modes,
batch processing, and generates a CSV/JSON manifest.

Author: Senior Python Developer
Version: 1.0.0
"""

import os
import sys
import csv
import json
import hashlib
import argparse
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext
from pathlib import Path
from datetime import datetime
from typing import Optional
import threading
import re

# ---------------------------------------------------------------------------
# Third-party imports (checked at runtime for clear error messages)
# ---------------------------------------------------------------------------
try:
    import fitz  # PyMuPDF
except ImportError:
    sys.exit("❌  PyMuPDF not found. Run:  pip install pymupdf")

try:
    from PIL import Image
    import io as _io
except ImportError:
    sys.exit("❌  Pillow not found. Run:  pip install Pillow")


# ===========================================================================
# CONFIGURATION
# ===========================================================================

# Minimum image dimensions to keep (filters out tiny icons/decorations)
MIN_WIDTH = 50
MIN_HEIGHT = 50

# Supported output image formats
SUPPORTED_FORMATS = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".webp"}

# Default output directory (relative to script location)
DEFAULT_OUTPUT_DIR = Path("output")

# Default category rules: keyword → category name
# Users can extend/override these via CLI or GUI
DEFAULT_CATEGORY_RULES: dict[str, str] = {
    "sofa": "SOFA",
    "couch": "SOFA",
    "chair": "CHAIR",
    "table": "TABLE",
    "desk": "DESK",
    "bed": "BED",
    "wardrobe": "WARDROBE",
    "cabinet": "CABINET",
    "lamp": "LAMP",
    "shelf": "SHELF",
    "shelve": "SHELF",
    "rug": "RUG",
    "carpet": "RUG",
    "mirror": "MIRROR",
    "door": "DOOR",
    "window": "WINDOW",
    "kitchen": "KITCHEN",
    "bath": "BATHROOM",
    "outdoor": "OUTDOOR",
    "garden": "OUTDOOR",
}

FALLBACK_CATEGORY = "UNCATEGORIZED"


# ===========================================================================
# IMAGE EXTRACTION
# ===========================================================================

def extract_images_from_pdf(
    pdf_path: Path,
    progress_callback=None,
    log_callback=None,
) -> list[dict]:
    """
    Extract all embedded images from a PDF file using PyMuPDF.

    Each returned dict contains:
        xref        – internal PDF cross-reference number
        page_number – 1-based page index
        width       – image pixel width
        height      – image pixel height
        colorspace  – e.g. 'DeviceRGB'
        ext         – file extension inferred by PyMuPDF
        data        – raw image bytes
        img_hash    – sha256 of raw bytes (for deduplication)
    """

    def _log(msg: str):
        if log_callback:
            log_callback(msg)

    try:
        doc = fitz.open(str(pdf_path))
    except Exception as exc:
        raise ValueError(f"Cannot open PDF '{pdf_path}': {exc}") from exc

    if doc.page_count == 0:
        raise ValueError(f"PDF '{pdf_path}' has no pages.")

    total_pages = doc.page_count
    extracted: list[dict] = []
    seen_hashes: set[str] = set()

    for page_index in range(total_pages):
        page_number = page_index + 1
        page = doc[page_index]
        image_list = page.get_images(full=True)

        for img_info in image_list:
            xref = img_info[0]
            try:
                base_image = doc.extract_image(xref)
            except Exception as exc:
                _log(f"  ⚠  Page {page_number}: could not extract xref {xref}: {exc}")
                continue

            img_bytes = base_image["image"]
            width = base_image.get("width", 0)
            height = base_image.get("height", 0)
            ext = base_image.get("ext", "png").lower()
            colorspace = base_image.get("colorspace", "unknown")

            # Skip tiny decorative images
            if width < MIN_WIDTH or height < MIN_HEIGHT:
                continue

            # Deduplicate by hash
            img_hash = hashlib.sha256(img_bytes).hexdigest()
            if img_hash in seen_hashes:
                _log(f"  ↩  Page {page_number}: duplicate image skipped (xref {xref})")
                continue
            seen_hashes.add(img_hash)

            extracted.append(
                {
                    "xref": xref,
                    "page_number": page_number,
                    "width": width,
                    "height": height,
                    "colorspace": colorspace,
                    "ext": ext if f".{ext}" in SUPPORTED_FORMATS else "jpg",
                    "data": img_bytes,
                    "img_hash": img_hash,
                }
            )

        # Progress update
        if progress_callback:
            progress_callback(page_index + 1, total_pages)

    doc.close()
    return extracted


# ===========================================================================
# CATEGORISATION
# ===========================================================================

def infer_category_from_text(
    context_text: str,
    rules: dict[str, str],
) -> str:
    """
    Match a block of text against keyword→category rules (case-insensitive).
    Returns the first matching category or FALLBACK_CATEGORY.
    """
    lower_text = context_text.lower()
    for keyword, category in rules.items():
        if keyword in lower_text:
            return category.upper()
    return FALLBACK_CATEGORY


def build_page_text_map(pdf_path: Path) -> dict[int, str]:
    """
    Return a dict of {page_number: text_content} for all pages in the PDF.
    Used to match images to categories based on surrounding text.
    """
    page_texts: dict[int, str] = {}
    try:
        doc = fitz.open(str(pdf_path))
        for i in range(doc.page_count):
            page_texts[i + 1] = doc[i].get_text("text")
        doc.close()
    except Exception:
        pass  # If text extraction fails, categorisation falls back gracefully
    return page_texts


def categorise_images(
    images: list[dict],
    page_text_map: dict[int, str],
    rules: dict[str, str],
) -> list[dict]:
    """
    Assign a 'category' key to each image dict based on page text matching.
    Falls back to FALLBACK_CATEGORY when no match is found.
    """
    for img in images:
        page_text = page_text_map.get(img["page_number"], "")
        img["category"] = infer_category_from_text(page_text, rules)
    return images


# ===========================================================================
# FILE SAVING
# ===========================================================================

def build_output_paths(
    images: list[dict],
    output_root: Path,
) -> list[dict]:
    """
    Assign 'new_filename' and 'output_path' to each image.

    Naming scheme:  <CATEGORY>_<zero_padded_counter>.ext
    Counters are per-category and start at 001.
    """
    category_counters: dict[str, int] = {}

    for img in images:
        cat = img["category"]
        category_counters[cat] = category_counters.get(cat, 0) + 1
        counter = category_counters[cat]

        filename = f"{cat}_{counter:03d}.{img['ext']}"
        img["new_filename"] = filename
        img["output_path"] = output_root / cat / filename

    return images


def save_images(
    images: list[dict],
    progress_callback=None,
    log_callback=None,
) -> list[dict]:
    """
    Write image bytes to disk.  Creates category sub-directories as needed.
    Handles filename collisions by appending a suffix.
    """

    def _log(msg: str):
        if log_callback:
            log_callback(msg)

    total = len(images)
    for idx, img in enumerate(images):
        dest: Path = img["output_path"]
        dest.parent.mkdir(parents=True, exist_ok=True)

        # Collision guard – should rarely trigger with counter scheme
        if dest.exists():
            stem = dest.stem
            suffix = dest.suffix
            dest = dest.with_name(f"{stem}_dup{idx}{suffix}")
            img["output_path"] = dest
            img["new_filename"] = dest.name
            _log(f"  ⚠  Collision avoided → renamed to {dest.name}")

        try:
            # Use Pillow to normalise format and handle exotic colour spaces
            pil_img = Image.open(_io.BytesIO(img["data"]))
            # Convert CMYK / palette images to RGB for broad compatibility
            if pil_img.mode not in ("RGB", "RGBA", "L"):
                pil_img = pil_img.convert("RGB")
            pil_img.save(str(dest), quality=95)
            img["save_status"] = "ok"
        except Exception as exc:
            # Last-resort: write raw bytes
            try:
                dest.write_bytes(img["data"])
                img["save_status"] = "raw"
                _log(f"  ⚠  Pillow failed for {dest.name}, wrote raw bytes: {exc}")
            except Exception as exc2:
                img["save_status"] = f"error: {exc2}"
                _log(f"  ❌  Could not save {dest.name}: {exc2}")

        if progress_callback:
            progress_callback(idx + 1, total)

    return images


# ===========================================================================
# MANIFEST (CSV + JSON)
# ===========================================================================

def write_manifest(
    images: list[dict],
    output_root: Path,
    pdf_name: str,
) -> tuple[Path, Path]:
    """
    Write a CSV and a JSON manifest summarising the extraction.
    Returns (csv_path, json_path).
    """
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_name = f"manifest_{Path(pdf_name).stem}_{timestamp}"

    csv_path = output_root / f"{base_name}.csv"
    json_path = output_root / f"{base_name}.json"

    rows = []
    for img in images:
        rows.append(
            {
                "pdf_source": pdf_name,
                "page_number": img["page_number"],
                "xref": img["xref"],
                "original_ext": img["ext"],
                "category": img["category"],
                "new_filename": img.get("new_filename", ""),
                "output_path": str(img.get("output_path", "")),
                "width_px": img["width"],
                "height_px": img["height"],
                "colorspace": img["colorspace"],
                "img_hash_sha256": img["img_hash"],
                "save_status": img.get("save_status", "pending"),
            }
        )

    # CSV
    output_root.mkdir(parents=True, exist_ok=True)
    if rows:
        with open(csv_path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)

    # JSON
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, indent=2, ensure_ascii=False)

    return csv_path, json_path


# ===========================================================================
# ORCHESTRATOR
# ===========================================================================

def process_pdf(
    pdf_path: str | Path,
    output_root: str | Path = DEFAULT_OUTPUT_DIR,
    category_rules: dict[str, str] | None = None,
    progress_callback=None,
    log_callback=None,
) -> dict:
    """
    Full pipeline: extract → categorise → rename → save → manifest.

    Returns a summary dict:
        {
            'pdf': str,
            'total_found': int,
            'total_saved': int,
            'categories': dict[category → count],
            'csv_path': str,
            'json_path': str,
            'errors': list[str],
        }
    """

    def _log(msg):
        if log_callback:
            log_callback(msg)

    pdf_path = Path(pdf_path)
    output_root = Path(output_root)
    rules = category_rules if category_rules else DEFAULT_CATEGORY_RULES

    summary = {
        "pdf": str(pdf_path),
        "total_found": 0,
        "total_saved": 0,
        "categories": {},
        "csv_path": "",
        "json_path": "",
        "errors": [],
    }

    # --- Validation ---
    if not pdf_path.exists():
        summary["errors"].append(f"File not found: {pdf_path}")
        return summary
    if pdf_path.suffix.lower() != ".pdf":
        summary["errors"].append(f"Not a PDF file: {pdf_path.name}")
        return summary

    _log(f"📄  Processing: {pdf_path.name}")

    # --- Step 1: Extract ---
    _log("🔍  Extracting images …")
    try:
        images = extract_images_from_pdf(
            pdf_path,
            progress_callback=lambda cur, tot: progress_callback and
            progress_callback("extract", cur, tot),
            log_callback=log_callback,
        )
    except ValueError as exc:
        summary["errors"].append(str(exc))
        return summary

    summary["total_found"] = len(images)
    _log(f"   Found {len(images)} unique image(s).")

    if not images:
        _log("⚠  No images found in this PDF.")
        return summary

    # --- Step 2: Categorise ---
    _log("🏷️  Categorising …")
    page_text_map = build_page_text_map(pdf_path)
    images = categorise_images(images, page_text_map, rules)

    # --- Step 3: Assign output paths ---
    images = build_output_paths(images, output_root)

    # --- Step 4: Save ---
    _log("💾  Saving images …")
    images = save_images(
        images,
        progress_callback=lambda cur, tot: progress_callback and
        progress_callback("save", cur, tot),
        log_callback=log_callback,
    )

    # --- Step 5: Manifest ---
    _log("📋  Writing manifest …")
    csv_path, json_path = write_manifest(images, output_root, pdf_path.name)
    summary["csv_path"] = str(csv_path)
    summary["json_path"] = str(json_path)

    # --- Summary ---
    summary["total_saved"] = sum(
        1 for img in images if img.get("save_status") == "ok"
    )
    for img in images:
        cat = img["category"]
        summary["categories"][cat] = summary["categories"].get(cat, 0) + 1

    _log(f"✅  Done! Saved {summary['total_saved']} image(s).")
    return summary


# ===========================================================================
# GUI (Tkinter)
# ===========================================================================

class App(tk.Tk):
    """Main Tkinter application window."""

    def __init__(self):
        super().__init__()
        self.title("PDF Catalogue Image Extractor v1.0")
        self.resizable(True, True)
        self.minsize(720, 560)
        self.configure(bg="#1e1e2e")

        self._pdf_files: list[Path] = []
        self._output_dir = DEFAULT_OUTPUT_DIR
        self._category_rules = dict(DEFAULT_CATEGORY_RULES)
        self._running = False

        self._build_ui()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        PAD = dict(padx=10, pady=6)
        BG = "#1e1e2e"
        FG = "#cdd6f4"
        ACCENT = "#89b4fa"
        BTN_BG = "#313244"

        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TLabel", background=BG, foreground=FG, font=("Segoe UI", 10))
        style.configure("TFrame", background=BG)
        style.configure("TButton", background=BTN_BG, foreground=FG,
                         font=("Segoe UI", 10), borderwidth=0, relief="flat")
        style.map("TButton", background=[("active", "#45475a")])
        style.configure("TLabelframe", background=BG, foreground=ACCENT,
                         font=("Segoe UI", 10, "bold"), bordercolor="#585b70")
        style.configure("TLabelframe.Label", background=BG, foreground=ACCENT)
        style.configure("Horizontal.TProgressbar",
                        troughcolor="#313244", background=ACCENT, thickness=12)

        # ---------- Header ----------
        header = ttk.Label(
            self, text="📦 PDF Catalogue Image Extractor",
            font=("Segoe UI", 16, "bold"),
            foreground=ACCENT, background=BG,
        )
        header.pack(pady=(18, 4))
        ttk.Label(self, text="Extract, categorise & rename embedded images from PDF catalogues",
                  foreground="#a6adc8").pack(pady=(0, 12))

        # ---------- File selection ----------
        frm_files = ttk.LabelFrame(self, text="PDF File(s)", padding=10)
        frm_files.pack(fill="x", **PAD)

        self._listbox = tk.Listbox(
            frm_files, height=4, bg="#313244", fg=FG,
            selectbackground=ACCENT, font=("Segoe UI", 9),
            highlightthickness=0, relief="flat",
        )
        self._listbox.pack(fill="x", expand=True, side="left", padx=(0, 8))

        btn_frame = ttk.Frame(frm_files)
        btn_frame.pack(side="right", fill="y")
        ttk.Button(btn_frame, text="Add PDF(s)", command=self._add_pdfs).pack(fill="x", pady=2)
        ttk.Button(btn_frame, text="Clear", command=self._clear_pdfs).pack(fill="x", pady=2)

        # ---------- Output directory ----------
        frm_out = ttk.LabelFrame(self, text="Output Directory", padding=10)
        frm_out.pack(fill="x", **PAD)

        self._out_var = tk.StringVar(value=str(DEFAULT_OUTPUT_DIR.resolve()))
        ttk.Entry(frm_out, textvariable=self._out_var, font=("Segoe UI", 9)).pack(
            side="left", fill="x", expand=True, padx=(0, 8)
        )
        ttk.Button(frm_out, text="Browse", command=self._browse_output).pack(side="right")

        # ---------- Category rules ----------
        frm_rules = ttk.LabelFrame(self, text="Category Rules  (keyword=CATEGORY, one per line)", padding=10)
        frm_rules.pack(fill="x", **PAD)

        self._rules_text = tk.Text(
            frm_rules, height=5, bg="#313244", fg=FG,
            font=("Consolas", 9), insertbackground=FG,
            highlightthickness=0, relief="flat",
        )
        self._rules_text.pack(fill="x")
        self._load_default_rules()

        # ---------- Progress ----------
        frm_prog = ttk.LabelFrame(self, text="Progress", padding=10)
        frm_prog.pack(fill="x", **PAD)

        self._progress_label = ttk.Label(frm_prog, text="Idle")
        self._progress_label.pack(anchor="w")
        self._progress_bar = ttk.Progressbar(
            frm_prog, orient="horizontal", mode="determinate", length=500
        )
        self._progress_bar.pack(fill="x", pady=(4, 0))

        # ---------- Log ----------
        frm_log = ttk.LabelFrame(self, text="Log", padding=10)
        frm_log.pack(fill="both", expand=True, **PAD)

        self._log_box = scrolledtext.ScrolledText(
            frm_log, height=8, bg="#181825", fg="#a6e3a1",
            font=("Consolas", 9), state="disabled",
            highlightthickness=0, relief="flat",
        )
        self._log_box.pack(fill="both", expand=True)

        # ---------- Action buttons ----------
        btn_row = ttk.Frame(self)
        btn_row.pack(pady=10)

        self._run_btn = ttk.Button(
            btn_row, text="▶  Extract Images", command=self._run,
            style="Accent.TButton",
        )
        self._run_btn.pack(side="left", padx=6, ipadx=12, ipady=4)

        style.configure("Accent.TButton", background=ACCENT, foreground="#1e1e2e",
                         font=("Segoe UI", 11, "bold"))
        style.map("Accent.TButton", background=[("active", "#74c7ec")])

        ttk.Button(btn_row, text="Open Output Folder", command=self._open_output).pack(
            side="left", padx=6, ipadx=8, ipady=4
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _load_default_rules(self):
        self._rules_text.delete("1.0", "end")
        for kw, cat in DEFAULT_CATEGORY_RULES.items():
            self._rules_text.insert("end", f"{kw}={cat}\n")

    def _parse_rules_from_text(self) -> dict[str, str]:
        rules = {}
        for line in self._rules_text.get("1.0", "end").splitlines():
            line = line.strip()
            if "=" in line and line:
                kw, _, cat = line.partition("=")
                kw = kw.strip().lower()
                cat = cat.strip().upper()
                if kw and cat:
                    rules[kw] = cat
        return rules or DEFAULT_CATEGORY_RULES

    def _add_pdfs(self):
        paths = filedialog.askopenfilenames(
            title="Select PDF file(s)",
            filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
        )
        for p in paths:
            path = Path(p)
            if path not in self._pdf_files:
                self._pdf_files.append(path)
                self._listbox.insert("end", path.name)

    def _clear_pdfs(self):
        self._pdf_files.clear()
        self._listbox.delete(0, "end")

    def _browse_output(self):
        directory = filedialog.askdirectory(title="Select output directory")
        if directory:
            self._out_var.set(directory)

    def _open_output(self):
        out_dir = Path(self._out_var.get())
        out_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(out_dir)
        elif sys.platform == "darwin":
            os.system(f"open '{out_dir}'")
        else:
            os.system(f"xdg-open '{out_dir}'")

    def _log(self, msg: str):
        self._log_box.configure(state="normal")
        self._log_box.insert("end", msg + "\n")
        self._log_box.see("end")
        self._log_box.configure(state="disabled")
        self.update_idletasks()

    def _set_progress(self, stage: str, current: int, total: int):
        pct = int((current / total) * 100) if total else 0
        self._progress_bar["value"] = pct
        self._progress_label.configure(
            text=f"{stage.capitalize()}: {current}/{total} ({pct}%)"
        )
        self.update_idletasks()

    # ------------------------------------------------------------------
    # Run pipeline
    # ------------------------------------------------------------------

    def _run(self):
        if self._running:
            return
        if not self._pdf_files:
            messagebox.showwarning("No files", "Please add at least one PDF file.")
            return

        self._running = True
        self._run_btn.configure(state="disabled", text="⏳  Running …")

        thread = threading.Thread(target=self._run_worker, daemon=True)
        thread.start()

    def _run_worker(self):
        out_dir = Path(self._out_var.get())
        rules = self._parse_rules_from_text()

        all_summaries = []
        for pdf_path in self._pdf_files:
            self._log(f"\n{'─'*50}")
            summary = process_pdf(
                pdf_path=pdf_path,
                output_root=out_dir,
                category_rules=rules,
                progress_callback=lambda stage, cur, tot: self.after(
                    0, self._set_progress, stage, cur, tot
                ),
                log_callback=lambda msg: self.after(0, self._log, msg),
            )
            all_summaries.append(summary)

        # Final report
        self.after(0, self._show_final_report, all_summaries)

    def _show_final_report(self, summaries: list[dict]):
        self._running = False
        self._run_btn.configure(state="normal", text="▶  Extract Images")
        self._progress_bar["value"] = 100

        lines = ["\n" + "=" * 50, "BATCH COMPLETE", "=" * 50]
        for s in summaries:
            pdf_name = Path(s["pdf"]).name
            lines.append(f"\n📄 {pdf_name}")
            lines.append(f"   Found:  {s['total_found']}  |  Saved: {s['total_saved']}")
            for cat, cnt in s["categories"].items():
                lines.append(f"   {cat:20s}: {cnt}")
            if s["errors"]:
                for e in s["errors"]:
                    lines.append(f"   ❌ {e}")
            if s["csv_path"]:
                lines.append(f"   CSV → {s['csv_path']}")

        for line in lines:
            self._log(line)

        messagebox.showinfo(
            "Extraction Complete",
            f"Processed {len(summaries)} PDF(s).\n"
            f"Check the log and output folder for details.",
        )


# ===========================================================================
# CLI
# ===========================================================================

def cli_main():
    """Command-line interface for the extractor."""

    parser = argparse.ArgumentParser(
        description="PDF Catalogue Image Extractor — extract, categorise & rename images from PDFs.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python pdf_extractor.py catalogue.pdf
  python pdf_extractor.py catalogue.pdf -o ./extracted
  python pdf_extractor.py *.pdf -o ./extracted --rules sofa=SOFA,table=TABLE
  python pdf_extractor.py --gui
        """,
    )
    parser.add_argument(
        "pdfs",
        nargs="*",
        help="One or more PDF files to process.",
    )
    parser.add_argument(
        "-o", "--output",
        default=str(DEFAULT_OUTPUT_DIR),
        help=f"Output directory (default: {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--rules",
        default="",
        help="Comma-separated keyword=CATEGORY pairs, e.g. sofa=SOFA,table=TABLE",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="Launch the graphical user interface.",
    )

    args = parser.parse_args()

    # Launch GUI if requested or no arguments given
    if args.gui or (not args.pdfs):
        app = App()
        app.mainloop()
        return

    # Parse custom rules
    rules = dict(DEFAULT_CATEGORY_RULES)
    if args.rules:
        for pair in args.rules.split(","):
            pair = pair.strip()
            if "=" in pair:
                kw, _, cat = pair.partition("=")
                rules[kw.strip().lower()] = cat.strip().upper()

    output_dir = Path(args.output)

    # Resolve glob patterns on Windows
    pdf_paths: list[Path] = []
    for pattern in args.pdfs:
        matched = list(Path(".").glob(pattern))
        if matched:
            pdf_paths.extend([p for p in matched if p.suffix.lower() == ".pdf"])
        else:
            pdf_paths.append(Path(pattern))

    if not pdf_paths:
        print("❌  No PDF files specified.")
        parser.print_help()
        sys.exit(1)

    print(f"🗂  Output directory: {output_dir.resolve()}")
    print(f"📋  Category rules: {len(rules)} keyword(s)")
    print()

    for pdf_path in pdf_paths:
        print(f"{'─'*60}")

        # Simple CLI progress bar
        def cli_progress(stage: str, current: int, total: int):
            bar_len = 30
            filled = int(bar_len * current / total) if total else 0
            bar = "█" * filled + "░" * (bar_len - filled)
            pct = int(100 * current / total) if total else 0
            print(f"\r  [{stage[:6]:6s}] [{bar}] {pct:3d}%", end="", flush=True)
            if current == total:
                print()  # newline at end

        summary = process_pdf(
            pdf_path=pdf_path,
            output_root=output_dir,
            category_rules=rules,
            progress_callback=cli_progress,
            log_callback=print,
        )

        print()
        if summary["errors"]:
            for err in summary["errors"]:
                print(f"  ❌  {err}")
        else:
            print(f"  ✅  Found: {summary['total_found']}  |  Saved: {summary['total_saved']}")
            for cat, cnt in summary["categories"].items():
                print(f"      {cat:<20}: {cnt} image(s)")
            print(f"  📄  CSV  → {summary['csv_path']}")
            print(f"  📄  JSON → {summary['json_path']}")


# ===========================================================================
# ENTRY POINT
# ===========================================================================

if __name__ == "__main__":
    import io as _io  # ensure available at module scope after reimport guard
    cli_main()
