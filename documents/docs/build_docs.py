"""Build the OpenCapture Sphinx reference PDF and HTML documentation."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import sys

DOCS_DIR = Path(__file__).resolve().parent
SRC_DIR = DOCS_DIR / "src"
BUILD_DIR = DOCS_DIR / "_build"
HTML_DIR = BUILD_DIR / "html"
LATEX_DIR = BUILD_DIR / "latex"
DOCTREES_DIR = BUILD_DIR / "doctrees"
PDF_DIR = DOCS_DIR / "pdf"
PDF_NAME = "OpenCapture.pdf"


def run(command: list[str], cwd: Path | None = None) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, check=True)


def build_pdf(strict: bool = True) -> Path:
    sphinx_cmd = [
        sys.executable,
        "-B",
        "-m",
        "sphinx",
        "-b",
        "latex",
        "-d",
        str(DOCTREES_DIR / "latex"),
    ]
    if strict:
        sphinx_cmd.extend(["-W", "--keep-going"])
    sphinx_cmd.extend([str(SRC_DIR), str(LATEX_DIR)])
    run(sphinx_cmd)

    tex_file = LATEX_DIR / "OpenCapture.tex"
    if not tex_file.is_file():
        raise FileNotFoundError(f"Expected LaTeX file was not generated: {tex_file}")

    latexmk = shutil.which("latexmk")
    perl = shutil.which("perl")
    pdflatex = shutil.which("pdflatex")
    if latexmk is not None and perl is not None:
        run(
            [
                latexmk,
                "-pdf",
                "-interaction=nonstopmode",
                "-halt-on-error",
                tex_file.name,
            ],
            cwd=LATEX_DIR,
        )
    elif pdflatex is not None:
        makeindex = shutil.which("makeindex")
        pdflatex_cmd = [pdflatex]
        if shutil.which("miktex") is not None:
            pdflatex_cmd.append("--enable-installer")
        pdflatex_cmd.extend(["-interaction=nonstopmode", "-halt-on-error", tex_file.name])
        for _ in range(2):
            run(pdflatex_cmd, cwd=LATEX_DIR)
        if makeindex is not None and (LATEX_DIR / "OpenCapture.idx").is_file():
            run([makeindex, "-s", "python.ist", "OpenCapture.idx"], cwd=LATEX_DIR)
            run(pdflatex_cmd, cwd=LATEX_DIR)
    else:
        raise RuntimeError(
            "Neither latexmk+perl nor pdflatex was found on PATH. Install MiKTeX or TeX Live to compile the PDF."
        )

    built_pdf = LATEX_DIR / PDF_NAME
    if not built_pdf.is_file():
        raise FileNotFoundError(f"LaTeX completed without producing {built_pdf}")

    PDF_DIR.mkdir(parents=True, exist_ok=True)
    target_pdf = PDF_DIR / PDF_NAME
    shutil.copy2(built_pdf, target_pdf)
    print(f"Copied compiled PDF to {target_pdf}", flush=True)
    return target_pdf


def build_html(output_dir: Path = HTML_DIR, strict: bool = True) -> Path:
    sphinx_cmd = [
        sys.executable,
        "-B",
        "-m",
        "sphinx",
        "-b",
        "html",
        "-d",
        str(DOCTREES_DIR / "html"),
    ]
    if strict:
        sphinx_cmd.extend(["-W", "--keep-going"])
    sphinx_cmd.extend([str(SRC_DIR), str(output_dir)])
    run(sphinx_cmd)
    print(f"Built HTML documentation in {output_dir}", flush=True)
    return output_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pdf-only", action="store_true", help="build only the LaTeX PDF")
    mode.add_argument("--html-only", action="store_true", help="build only the HTML site")
    parser.add_argument(
        "--html-dir",
        type=Path,
        default=HTML_DIR,
        help="output directory for HTML documentation",
    )
    parser.add_argument(
        "--no-strict",
        action="store_true",
        help="do not treat Sphinx warnings as errors",
    )
    args = parser.parse_args(argv)
    strict = not args.no_strict

    if not args.html_only:
        build_pdf(strict=strict)
    if not args.pdf_only:
        build_html(output_dir=args.html_dir, strict=strict)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
