"""Sphinx configuration for the OpenCapture documentation."""

from importlib.util import find_spec
import os
from pathlib import Path
import sys

# Keep import caches inside the documentation build.
sys.dont_write_bytecode = True
DOCS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = DOCS_DIR.parents[1]

# Document this checkout rather than an older installed copy of OpenCapture.
sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("MPLCONFIGDIR", str(DOCS_DIR / "_build" / "matplotlib"))
os.environ.setdefault("MPLBACKEND", "Agg")

version_file = REPO_ROOT / "opencapture" / "VERSION"
release = version_file.read_text(encoding="utf-8").strip() if version_file.is_file() else "0.4.0"

project = "OpenCapture"
copyright = "2026, OpenPIV"
author = "Erich Zimmer"
version = release
language = "en"
root_doc = "index"

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.autosummary",
    "sphinx.ext.githubpages",
    "sphinx.ext.mathjax",
    "sphinx.ext.napoleon",
    "sphinx_design",
]

exclude_patterns = ["**/.ipynb_checkpoints/**", "Thumbs.db", ".DS_Store"]
napoleon_google_docstring = False
napoleon_numpy_docstring = True
autodoc_typehints = "description"
autodoc_member_order = "bysource"

# Mock hardware/runtime libraries only when absent so autodoc works cleanly
# in documentation-only environments without vendor SDKs installed.
_OPTIONAL_AUTODOC_IMPORTS = (
    "harvesters",
    "harvesters.core",
    "genicam",
    "genicam.genapi",
    "genicam.gentl",
    "serial",
    "serial.tools",
    "serial.tools.list_ports",
    "flask",
    "werkzeug",
    "werkzeug.exceptions",
    "filelock",
    "imageio",
    "imageio.v3",
    "numpy",
    "PIL",
    "ruamel",
    "ruamel.yaml",
    "ruamel.yaml.composer",
    "ruamel.yaml.constructor",
    "ruamel.yaml.error",
    "ruamel.yaml.events",
)
autodoc_mock_imports = [
    name for name in _OPTIONAL_AUTODOC_IMPORTS if find_spec(name.split(".", 1)[0]) is None
]

# Match the PyData theme and layout used by OpenSync and NumPy.
html_theme = "pydata_sphinx_theme"
html_title = "OpenCapture"
html_baseurl = "https://erichz.net/opencapture/"
_PDF_FILE = DOCS_DIR / "pdf" / "OpenCapture.pdf"
html_extra_path = [str(_PDF_FILE)] if _PDF_FILE.is_file() else []
html_static_path = ["_static"]
html_css_files = ["opencapture.css"]
html_logo = "_static/opencapture_logo.svg"
html_favicon = "_static/opencapture_logo.svg"
html_context = {"default_mode": "light"}
html_sidebars = {
    "index": [],
    "examples/index": [],
}
html_theme_options = {
    "logo": {"text": "OpenCapture"},
    "navbar_align": "left",
    "show_prev_next": False,
    "navigation_depth": 3,
    "icon_links": [
        {
            "name": "GitHub",
            "url": "https://github.com/ErichZimmer/opencapture",
            "icon": "fa-brands fa-github",
        },
    ],
}

# -- Options for LaTeX / PDF output ------------------------------------------
# Compiles the full Sphinx documentation tree into a single table-of-contents
# PDF reference manual (similar to NumPy and OpenPIV-Python).
latex_engine = "pdflatex"
latex_documents = [
    (
        "pdf_index",
        "OpenCapture.tex",
        "OpenCapture Documentation",
        "OpenPIV / Erich Zimmer",
        "manual",
    ),
]
latex_show_urls = "footnote"
latex_domain_indices = True
latex_elements = {
    "papersize": "letterpaper",
    "pointsize": "10pt",
    "extraclassoptions": "openany,oneside",
    "figure_align": "H",
    "tableofcontents": r"\setcounter{tocdepth}{2}\sphinxtableofcontents",
    "preamble": r"""
\DeclareUnicodeCharacter{00B5}{\ensuremath{\mu}}
\DeclareUnicodeCharacter{03BC}{\ensuremath{\mu}}
\DeclareUnicodeCharacter{0394}{\ensuremath{\Delta}}
\DeclareUnicodeCharacter{00D7}{\ensuremath{\times}}
\DeclareUnicodeCharacter{2212}{\ensuremath{-}}
\DeclareUnicodeCharacter{2192}{\ensuremath{\rightarrow}}
\DeclareUnicodeCharacter{2264}{\ensuremath{\le}}
\DeclareUnicodeCharacter{2265}{\ensuremath{\ge}}
\DeclareUnicodeCharacter{2026}{\ldots}
\makeatletter
\@ifpackageloaded{fancyvrb}{%
  \def\FV@tag@vmode{}%
  \def\FV@tag@para{}%
  \def\FV@tag@listbegin{}%
  \def\FV@tag@listend{}%
  \def\FV@tag@linebegin{}%
  \def\FV@tag@lineend{}%
  \def\FV@tag@line#1{#1}%
  \def\FV@tag@number#1{#1}%
  \def\FV@tag@artifact#1{#1}%
  \def\FV@tag@label#1{#1}%
  \def\FV@tag@inlinebegin{}%
  \def\FV@tag@inlineend{}%
  \def\FV@tag@boxbegin{}%
  \def\FV@tag@boxend{}%
  \def\FV@tag@boxline#1{#1}%
}{}
\makeatother
""",
}


def configure_builder(app):
    """Exclude pdf_index from HTML builds so index.rst stays the sole root."""
    if app.builder.name != "latex":
        app.config.exclude_patterns.append("pdf_index.rst")


def configure_pdf_link(app, pagename, templatename, context, doctree):
    """Point the top navbar Reference PDF link directly at OpenCapture.pdf."""
    if "pathto" not in context:
        return

    context["theme_external_links"] = [
        {"name": "Reference PDF", "url": context["pathto"]("OpenCapture.pdf", 1)},
    ]


def setup(app):
    app.connect("builder-inited", configure_builder)
    app.connect("html-page-context", configure_pdf_link, priority=600)
