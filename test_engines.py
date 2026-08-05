"""
Smoke tests for obsidian-to-pdf.py engine support.

Tests cover:
  - Engine selection / CLI flag logic (unit tests with mocks)
  - Regression tests for existing functions (resolve_wikilinks, ensure_list_spacing)
  - End-to-end CLI tests (subprocess, skip if engines not on PATH)
  - Cross-engine content parity (differential, skip if either engine unavailable)
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

import pytest

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPT = SCRIPT_DIR / "obsidian-to-pdf.py"
TEST_VAULT = SCRIPT_DIR / "test-vault"
FONT_DIR = SCRIPT_DIR / "fonts" / "eb-garamond"

# Fixture documents in the test vault. MAIN_DOC exercises a table, footnotes,
# wikilinks, a callout and maths; IMAGE_DOC embeds one ![[wikilink]] image.
MAIN_DOC = TEST_VAULT / "New Zealand.md"
IMAGE_DOC = TEST_VAULT / "Geography of New Zealand.md"

# ---------------------------------------------------------------------------
# Import helpers from the script (for unit tests)
# ---------------------------------------------------------------------------
import importlib.util

_spec = importlib.util.spec_from_file_location("obsidian_to_pdf", str(SCRIPT))
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

resolve_wikilinks = _mod.resolve_wikilinks
ensure_list_spacing = _mod.ensure_list_spacing
detect_engine = _mod.detect_engine
check_pandoc_version_for_typst = _mod.check_pandoc_version_for_typst
build_typst_cmd = _mod.build_typst_cmd
build_latex_cmd = _mod.build_latex_cmd
latex_header = _mod.latex_header
typst_template = _mod.typst_template
lua_table_filter = _mod.lua_table_filter
TABLE_STYLES = _mod.TABLE_STYLES
substitute_emoji = _mod.substitute_emoji
latex_font_fallback_header = _mod.latex_font_fallback_header
find_emoji_font = _mod.find_emoji_font
font_charset = _mod.font_charset
pandoc_version = _mod.pandoc_version
pandoc_supports_typst = _mod.pandoc_supports_typst
extract_pdf_page = _mod.extract_pdf_page
EMOJI_TO_TEXT = _mod.EMOJI_TO_TEXT

# ---------------------------------------------------------------------------
# Engine availability helpers
# ---------------------------------------------------------------------------
HAS_XELATEX = shutil.which("xelatex") is not None
HAS_PDFLATEX = shutil.which("pdflatex") is not None
HAS_LATEX = HAS_XELATEX or HAS_PDFLATEX
HAS_TYPST = shutil.which("typst") is not None
HAS_PANDOC = shutil.which("pandoc") is not None

skip_no_latex = pytest.mark.skipif(not HAS_LATEX, reason="No LaTeX engine on PATH")
skip_no_typst = pytest.mark.skipif(not HAS_TYPST, reason="typst not on PATH")
skip_no_pandoc = pytest.mark.skipif(not HAS_PANDOC, reason="pandoc not on PATH")
skip_no_both = pytest.mark.skipif(
    not (HAS_LATEX and HAS_TYPST), reason="Need both LaTeX and Typst"
)


def _pandoc_version_ok():
    """Return True if pandoc >= 3.1.7."""
    if not HAS_PANDOC:
        return False
    try:
        import re
        out = subprocess.run(
            ["pandoc", "--version"], capture_output=True, text=True
        ).stdout
        ver = out.splitlines()[0].split()[-1]
        parts = [int(re.match(r'(\d+)', x).group(1)) for x in ver.split(".")]
        return tuple(parts) >= (3, 1, 7)
    except Exception:
        return False


PANDOC_OK_FOR_TYPST = _pandoc_version_ok()
skip_no_typst_full = pytest.mark.skipif(
    not (HAS_TYPST and PANDOC_OK_FOR_TYPST and HAS_PANDOC),
    reason="Typst or pandoc >= 3.1.7 not available",
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture
def tmp_dir():
    d = tempfile.mkdtemp(prefix="test-obsidian-")
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def cleanup_pdfs():
    """Remove generated PDFs in test-vault after test."""
    yield
    for pdf in TEST_VAULT.glob("*.pdf"):
        pdf.unlink(missing_ok=True)


# ===================================================================
# 2. Engine selection and CLI flag tests (unit tests with mocks)
# ===================================================================


class TestDetectEngine:
    """Tests 8-13: engine detection logic."""

    def test_auto_prefers_typst_when_both_available(self):
        """Test 8: Auto-detection prefers Typst over LaTeX (best emoji support)."""
        def fake_which(name):
            return {
                "xelatex": "/usr/local/bin/xelatex",
                "pdflatex": "/usr/local/bin/pdflatex",
                "typst": "/usr/local/bin/typst",
                "pandoc": "/usr/local/bin/pandoc",
            }.get(name)

        with mock.patch("shutil.which", side_effect=fake_which):
            engine, engine_name = detect_engine("auto")
        assert engine == "typst"
        assert engine_name == "typst"

    def test_auto_falls_back_to_latex_when_pandoc_too_old(self):
        """Typst-first must not strand users whose pandoc predates 3.1.7."""
        def fake_which(name):
            return {
                "xelatex": "/usr/local/bin/xelatex",
                "typst": "/usr/local/bin/typst",
                "pandoc": "/usr/local/bin/pandoc",
            }.get(name)

        with mock.patch("shutil.which", side_effect=fake_which):
            engine, engine_name = detect_engine("auto", typst_supported=False)
        assert engine == "latex"
        assert engine_name == "xelatex"

    def test_auto_errors_when_typst_unusable_and_no_latex(self, capsys):
        """Old pandoc plus Typst-only should name the actual problem."""
        def fake_which(name):
            return {
                "typst": "/usr/local/bin/typst",
                "pandoc": "/usr/local/bin/pandoc",
            }.get(name)

        with mock.patch("shutil.which", side_effect=fake_which):
            with pytest.raises(SystemExit):
                detect_engine("auto", typst_supported=False)
        captured = capsys.readouterr()
        assert "pandoc >= 3.1.7" in captured.out
        assert "brew install pandoc" in captured.out

    def test_auto_selects_typst_when_no_latex(self):
        """Test 9: Auto-detection falls back to Typst."""
        def fake_which(name):
            return {
                "typst": "/usr/local/bin/typst",
                "pandoc": "/usr/local/bin/pandoc",
            }.get(name)

        with mock.patch("shutil.which", side_effect=fake_which):
            engine, engine_name = detect_engine("auto")
        assert engine == "typst"
        assert engine_name == "typst"

    def test_auto_prefers_xelatex_over_pdflatex(self):
        """Test 10: Auto-detection prefers xelatex over pdflatex."""
        def fake_which(name):
            return {
                "xelatex": "/usr/local/bin/xelatex",
                "pdflatex": "/usr/local/bin/pdflatex",
                "pandoc": "/usr/local/bin/pandoc",
            }.get(name)

        with mock.patch("shutil.which", side_effect=fake_which):
            engine, engine_name = detect_engine("auto")
        assert engine_name == "xelatex"

    def test_auto_errors_when_no_engine(self, capsys):
        """Test 11: Auto-detection errors when no engine found."""
        def fake_which(name):
            if name == "pandoc":
                return "/usr/local/bin/pandoc"
            return None

        with mock.patch("shutil.which", side_effect=fake_which):
            with pytest.raises(SystemExit):
                detect_engine("auto")
        captured = capsys.readouterr()
        assert "brew install typst" in captured.out
        assert "brew install --cask mactex" in captured.out

    def test_explicit_typst_errors_when_missing(self, capsys):
        """Test 12: --engine typst errors when typst not installed."""
        def fake_which(name):
            if name == "pandoc":
                return "/usr/local/bin/pandoc"
            return None

        with mock.patch("shutil.which", side_effect=fake_which):
            with pytest.raises(SystemExit):
                detect_engine("typst")
        captured = capsys.readouterr()
        assert "not found" in captured.out.lower()

    def test_explicit_latex_errors_when_missing(self, capsys):
        """Test 13: --engine latex errors when no LaTeX installed."""
        def fake_which(name):
            if name == "pandoc":
                return "/usr/local/bin/pandoc"
            return None

        with mock.patch("shutil.which", side_effect=fake_which):
            with pytest.raises(SystemExit):
                detect_engine("latex")
        captured = capsys.readouterr()
        assert "no latex engine found" in captured.out.lower()


class TestPandocVersionCheck:
    """Tests 14-15: pandoc version check for Typst."""

    def test_rejects_old_pandoc(self):
        """Test 14: Rejects pandoc < 3.1.7 for Typst."""
        fake_result = mock.Mock()
        fake_result.returncode = 0
        fake_result.stdout = "pandoc 3.1.6\nCompiled with pandoc-types..."
        with mock.patch("subprocess.run", return_value=fake_result):
            with pytest.raises(SystemExit):
                check_pandoc_version_for_typst("/usr/local/bin/pandoc")

    def test_accepts_sufficient_pandoc_317(self):
        """Test 15a: Accepts pandoc 3.1.7."""
        fake_result = mock.Mock()
        fake_result.returncode = 0
        fake_result.stdout = "pandoc 3.1.7\nCompiled with pandoc-types..."
        with mock.patch("subprocess.run", return_value=fake_result):
            check_pandoc_version_for_typst("/usr/local/bin/pandoc")  # should not raise

    def test_accepts_sufficient_pandoc_350(self):
        """Test 15b: Accepts pandoc 3.5.0."""
        fake_result = mock.Mock()
        fake_result.returncode = 0
        fake_result.stdout = "pandoc 3.5.0\nCompiled with pandoc-types..."
        with mock.patch("subprocess.run", return_value=fake_result):
            check_pandoc_version_for_typst("/usr/local/bin/pandoc")  # should not raise

    def test_handles_rc_suffix(self):
        """Test 15c: Handles version strings with non-numeric suffixes like 3.1.7-rc1."""
        fake_result = mock.Mock()
        fake_result.returncode = 0
        fake_result.stdout = "pandoc 3.1.7-rc1\nCompiled with pandoc-types..."
        with mock.patch("subprocess.run", return_value=fake_result):
            check_pandoc_version_for_typst("/usr/local/bin/pandoc")  # should not raise

    def test_rejects_old_pandoc_with_rc_suffix(self):
        """Test 15d: Rejects old pandoc even with rc suffix."""
        fake_result = mock.Mock()
        fake_result.returncode = 0
        fake_result.stdout = "pandoc 3.1.6-rc2\nCompiled with pandoc-types..."
        with mock.patch("subprocess.run", return_value=fake_result):
            with pytest.raises(SystemExit):
                check_pandoc_version_for_typst("/usr/local/bin/pandoc")

    def test_uses_provided_pandoc_path(self):
        """Test 15e: Uses the provided pandoc path, not bare 'pandoc'."""
        fake_result = mock.Mock()
        fake_result.returncode = 0
        fake_result.stdout = "pandoc 3.5.0\nCompiled with pandoc-types..."
        with mock.patch("subprocess.run", return_value=fake_result) as mock_run:
            check_pandoc_version_for_typst("/custom/path/pandoc")
        mock_run.assert_called_once()
        assert mock_run.call_args[0][0][0] == "/custom/path/pandoc"


class TestInvalidEngine:
    """Test 16: invalid --engine value rejected by argparse."""

    def test_invalid_engine_rejected_any_env(self):
        """Argparse rejects invalid --engine values before any engine check."""
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--engine", "foobar", "dummy.md"],
            capture_output=True,
            text=True,
            cwd=str(SCRIPT_DIR),
        )
        assert result.returncode != 0
        assert "invalid choice" in result.stderr.lower()


# ===================================================================
# 3. Regression tests for existing functions
# ===================================================================


class TestResolveWikilinks:
    """Tests 17-19: wikilink resolution."""

    def test_image_embed(self, tmp_dir):
        """Test 17: ![[image.png]] resolves to standard markdown."""
        img_path = os.path.join(tmp_dir, "photo.png")
        Path(img_path).touch()
        result, count = resolve_wikilinks("Look: ![[photo.png]]", tmp_dir, tmp_dir)
        assert count == 1
        assert f"![](/{tmp_dir}/photo.png)" in result or f"![]({img_path})" in result

    def test_caption_syntax(self, tmp_dir):
        """Test 18: ![[image.png|My Caption]] preserves caption."""
        img_path = os.path.join(tmp_dir, "photo.png")
        Path(img_path).touch()
        result, count = resolve_wikilinks(
            "![[photo.png|A nice photo]]", tmp_dir, tmp_dir
        )
        assert count == 1
        assert "![A nice photo](" in result

    def test_missing_file(self, tmp_dir):
        """Test 19: Missing file gives placeholder text."""
        result, count = resolve_wikilinks("![[nonexistent.png]]", tmp_dir, tmp_dir)
        assert count == 0
        assert "[Missing: nonexistent.png]" in result


class TestEnsureListSpacing:
    """Tests 20-22: list spacing."""

    def test_inserts_blank_before_list(self):
        """Test 20: Inserts blank line before first list item."""
        text = "Some text\n1. First item\n2. Second item"
        result = ensure_list_spacing(text)
        assert result == "Some text\n\n1. First item\n2. Second item"

    def test_idempotent(self):
        """Test 21: No extra blank if one already exists."""
        text = "Some text\n\n- First item\n- Second item"
        result = ensure_list_spacing(text)
        assert result == text

    @pytest.mark.parametrize("marker", ["-", "*", "+"])
    def test_bullet_markers(self, marker):
        """Test 22: Works for all bullet markers."""
        text = f"Text\n{marker} item"
        result = ensure_list_spacing(text)
        assert result == f"Text\n\n{marker} item"


# ===================================================================
# 1. End-to-end CLI tests
# ===================================================================


class TestLatexEndToEnd:
    """Tests 1, 4: LaTeX end-to-end."""

    @skip_no_pandoc
    @skip_no_latex
    def test_latex_produces_pdf(self, cleanup_pdfs):
        """Test 1: LaTeX engine produces valid PDF."""
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--engine",
                "latex",
                str(MAIN_DOC),
            ],
            capture_output=True,
            text=True,
            cwd=str(SCRIPT_DIR),
        )
        assert result.returncode == 0, f"stderr: {result.stderr}"
        pdf = MAIN_DOC.with_suffix(".pdf")
        assert pdf.exists()
        assert pdf.stat().st_size > 1024
        assert "Using PDF engine:" in result.stdout

    @skip_no_pandoc
    @skip_no_latex
    def test_latex_pdf_content(self, cleanup_pdfs):
        """Test 4: LaTeX PDF contains expected text."""
        subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--engine",
                "latex",
                str(MAIN_DOC),
            ],
            capture_output=True,
            text=True,
            cwd=str(SCRIPT_DIR),
        )
        pdf = MAIN_DOC.with_suffix(".pdf")
        if not pdf.exists():
            pytest.skip("PDF not generated")
        import fitz

        doc = fitz.open(str(pdf))
        text = "".join(page.get_text() for page in doc)
        doc.close()
        assert "New Zealand" in text
        assert "Wellington" in text
        assert "Auckland" in text


class TestTypstEndToEnd:
    """Tests 2, 3, 5, 7: Typst end-to-end."""

    @skip_no_pandoc
    @skip_no_typst_full
    def test_typst_produces_pdf(self, cleanup_pdfs):
        """Test 2: Typst engine produces valid PDF."""
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--engine",
                "typst",
                str(MAIN_DOC),
            ],
            capture_output=True,
            text=True,
            cwd=str(SCRIPT_DIR),
        )
        assert result.returncode == 0, f"stderr: {result.stderr}"
        pdf = MAIN_DOC.with_suffix(".pdf")
        assert pdf.exists()
        assert pdf.stat().st_size > 1024
        assert "Using PDF engine:" in result.stdout
        assert "typst" in result.stdout.lower()

    @skip_no_pandoc
    @skip_no_typst_full
    def test_typst_pdf_content(self, cleanup_pdfs):
        """Test 3: Typst PDF contains expected text."""
        subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--engine",
                "typst",
                str(MAIN_DOC),
            ],
            capture_output=True,
            text=True,
            cwd=str(SCRIPT_DIR),
        )
        pdf = MAIN_DOC.with_suffix(".pdf")
        if not pdf.exists():
            pytest.skip("PDF not generated")
        import fitz

        doc = fitz.open(str(pdf))
        text = "".join(page.get_text() for page in doc)
        doc.close()
        assert "New Zealand" in text
        assert "Wellington" in text
        assert "Auckland" in text

    @skip_no_pandoc
    @skip_no_typst_full
    def test_typst_pdf_uses_eb_garamond(self, cleanup_pdfs):
        """Test 5: Typst PDF embeds EB Garamond font."""
        subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--engine",
                "typst",
                str(MAIN_DOC),
            ],
            capture_output=True,
            text=True,
            cwd=str(SCRIPT_DIR),
        )
        pdf = MAIN_DOC.with_suffix(".pdf")
        if not pdf.exists():
            pytest.skip("PDF not generated")
        import fitz

        doc = fitz.open(str(pdf))
        fonts = set()
        for page in doc:
            for f in page.get_fonts():
                fonts.add(f[3])  # font name field
        doc.close()
        assert any("garamond" in fn.lower() for fn in fonts), f"Fonts found: {fonts}"

    @skip_no_pandoc
    @skip_no_typst_full
    def test_typst_wikilink_image(self, cleanup_pdfs):
        """Test 7: Wikilink image embedding works in Typst output."""
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--engine",
                "typst",
                str(IMAGE_DOC),
            ],
            capture_output=True,
            text=True,
            cwd=str(SCRIPT_DIR),
        )
        assert result.returncode == 0, f"stderr: {result.stderr}"
        assert "Resolved 1 image(s)" in result.stdout
        pdf = IMAGE_DOC.with_suffix(".pdf")
        assert pdf.exists()
        # Check for embedded image
        import fitz

        doc = fitz.open(str(pdf))
        images = doc[0].get_images() if len(doc) > 0 else []
        doc.close()
        assert len(images) >= 1, "Expected at least one image on page 1"


class TestAllVaultFiles:
    """Test 6: All test vault files produce PDFs with each engine."""

    @staticmethod
    def _vault_md_files():
        return sorted(TEST_VAULT.glob("*.md"))

    @skip_no_pandoc
    @skip_no_latex
    @pytest.mark.parametrize(
        "md_file",
        sorted((TEST_VAULT).glob("*.md")),
        ids=lambda p: p.name,
    )
    def test_latex_all_vault(self, md_file, cleanup_pdfs):
        """Test 6 (latex): Every md file converts with LaTeX."""
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--engine", "latex", str(md_file)],
            capture_output=True,
            text=True,
            cwd=str(SCRIPT_DIR),
        )
        assert result.returncode == 0, f"Failed: {md_file.name}\nstderr: {result.stderr}"
        pdf = md_file.with_suffix(".pdf")
        assert pdf.exists()
        assert pdf.stat().st_size > 1024

    @skip_no_pandoc
    @skip_no_typst_full
    @pytest.mark.parametrize(
        "md_file",
        sorted((TEST_VAULT).glob("*.md")),
        ids=lambda p: p.name,
    )
    def test_typst_all_vault(self, md_file, cleanup_pdfs):
        """Test 6 (typst): Every md file converts with Typst."""
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--engine", "typst", str(md_file)],
            capture_output=True,
            text=True,
            cwd=str(SCRIPT_DIR),
        )
        assert result.returncode == 0, f"Failed: {md_file.name}\nstderr: {result.stderr}"
        pdf = md_file.with_suffix(".pdf")
        assert pdf.exists()
        assert pdf.stat().st_size > 1024


# ===================================================================
# 4. Cross-engine content parity tests
# ===================================================================


class TestCrossEngineParity:
    """Tests 23-25: Same content from both engines."""

    @skip_no_pandoc
    @skip_no_both
    @pytest.mark.skipif(not PANDOC_OK_FOR_TYPST, reason="pandoc < 3.1.7")
    def test_same_text_content(self, cleanup_pdfs, tmp_dir):
        """Test 23: Both engines produce PDFs with same substantive text."""
        md_src = MAIN_DOC
        import fitz

        texts = {}
        for engine in ("latex", "typst"):
            # Copy md to engine-specific temp file so outputs don't collide
            engine_md = os.path.join(tmp_dir, f"{md_src.stem}_{engine}.md")
            shutil.copy2(str(md_src), engine_md)
            engine_pdf = os.path.splitext(engine_md)[0] + ".pdf"
            subprocess.run(
                [sys.executable, str(SCRIPT), "--engine", engine, engine_md],
                capture_output=True,
                text=True,
                cwd=str(SCRIPT_DIR),
            )
            if not os.path.exists(engine_pdf):
                pytest.skip(f"PDF not generated for {engine}")
            doc = fitz.open(engine_pdf)
            texts[engine] = "".join(page.get_text() for page in doc)
            doc.close()

        for phrase in ["New Zealand", "Aotearoa", "Wellington", "Auckland", "Overview"]:
            for eng, text in texts.items():
                assert phrase.lower() in text.lower(), (
                    f"'{phrase}' not found in {eng} output"
                )

    @skip_no_pandoc
    @skip_no_both
    @pytest.mark.skipif(not PANDOC_OK_FOR_TYPST, reason="pandoc < 3.1.7")
    def test_table_content_both(self, cleanup_pdfs, tmp_dir):
        """Test 24: Table content present in both engine outputs."""
        md_src = MAIN_DOC
        import fitz

        for engine in ("latex", "typst"):
            engine_md = os.path.join(tmp_dir, f"{md_src.stem}_{engine}.md")
            shutil.copy2(str(md_src), engine_md)
            engine_pdf = os.path.splitext(engine_md)[0] + ".pdf"
            subprocess.run(
                [sys.executable, str(SCRIPT), "--engine", engine, engine_md],
                capture_output=True,
                text=True,
                cwd=str(SCRIPT_DIR),
            )
            doc = fitz.open(engine_pdf)
            text = "".join(page.get_text() for page in doc).lower()
            doc.close()
            # Cells from the "At a Glance" table
            assert "largest city" in text and "auckland" in text, (
                f"Table content not found in {engine} output"
            )

    @skip_no_pandoc
    @skip_no_both
    @pytest.mark.skipif(not PANDOC_OK_FOR_TYPST, reason="pandoc < 3.1.7")
    def test_footnote_content_both(self, cleanup_pdfs, tmp_dir):
        """Test 25: Footnote content present in both engine outputs."""
        md_src = MAIN_DOC
        import fitz

        for engine in ("latex", "typst"):
            engine_md = os.path.join(tmp_dir, f"{md_src.stem}_{engine}.md")
            shutil.copy2(str(md_src), engine_md)
            engine_pdf = os.path.splitext(engine_md)[0] + ".pdf"
            subprocess.run(
                [sys.executable, str(SCRIPT), "--engine", engine, engine_md],
                capture_output=True,
                text=True,
                cwd=str(SCRIPT_DIR),
            )
            if not os.path.exists(engine_pdf):
                pytest.skip(f"PDF not generated for {engine}")
            doc = fitz.open(engine_pdf)
            text = "".join(page.get_text() for page in doc)
            doc.close()
            # Footnote body text should appear somewhere in the PDF. LaTeX
            # hyphenates over line breaks ("Tas-\nman Sea"), so rejoin first.
            flat = text.replace("-\n", "").replace("\n", " ").lower()
            assert "tasman sea" in flat, (
                f"Footnote body text 'Tasman Sea' not found in {engine} output"
            )


# ===================================================================
# 4. Table styles (--tables)
# ===================================================================

TABLE_DOC = """# Tables

| Feature | Before | After |
|---------|--------|-------|
| Seats | Variable | 120 fixed |
| Votes per person | 1 | 2 |
| Small party representation | Minimal | Significant |
| Proportionality | Low | High |
"""


def _render_table_doc(tmp_dir, engine, style):
    """Render TABLE_DOC with the given engine and table style; return the PDF path."""
    md_path = os.path.join(tmp_dir, f"tables_{engine}_{style}.md")
    Path(md_path).write_text(TABLE_DOC, encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable, str(SCRIPT),
            "--engine", engine,
            "--tables", style,
            md_path,
        ],
        capture_output=True,
        text=True,
        cwd=str(SCRIPT_DIR),
    )
    assert result.returncode == 0, f"{engine}/{style} failed: {result.stderr}"
    pdf_path = os.path.splitext(md_path)[0] + ".pdf"
    assert os.path.exists(pdf_path)
    return pdf_path


def _table_marks(pdf_path):
    """Count stroked segments and light-grey fills drawn on page 1.

    The rules of a table are stroked paths; zebra shading is a filled
    rectangle. Counting them is how we tell the three styles apart without
    eyeballing the PDF.
    """
    import fitz

    doc = fitz.open(pdf_path)
    strokes = 0
    grey_fills = 0
    for drawing in doc[0].get_drawings():
        if drawing["type"] in ("s", "fs"):
            strokes += len(drawing["items"])
        if drawing["type"] in ("f", "fs"):
            fill = drawing.get("fill")
            # Subtle shading: light but not white
            if fill and all(0.85 < c < 0.999 for c in fill):
                grey_fills += len(drawing["items"])
    doc.close()
    return strokes, grey_fills


class TestTableStyleArgs:
    """--tables argument handling."""

    def test_invalid_style_rejected(self):
        """An unknown --tables value is rejected by argparse."""
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--tables", "sparkly", "dummy.md"],
            capture_output=True,
            text=True,
            cwd=str(SCRIPT_DIR),
        )
        assert result.returncode != 0
        assert "invalid choice" in result.stderr.lower()

    def test_help_lists_all_styles(self):
        """--help advertises every supported style."""
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--help"],
            capture_output=True,
            text=True,
            cwd=str(SCRIPT_DIR),
        )
        assert result.returncode == 0
        for style in TABLE_STYLES:
            assert style in result.stdout

    def test_bare_latex_header_unchanged(self):
        """bare must not perturb the LaTeX preamble that shipped before."""
        assert latex_header("bare") == _mod.LATEX_HEADER

    @pytest.mark.parametrize("style", ["grid", "zebra"])
    def test_styled_latex_header_supplies_table_packages(self, style):
        """The Lua filter hides tables from pandoc, so we must load longtable."""
        header = latex_header(style)
        assert "\\usepackage{longtable,booktabs,array}" in header
        assert "\\newcounter{none}" in header
        assert "\\usepackage{colortbl}" in header

    @pytest.mark.parametrize("style", TABLE_STYLES)
    def test_typst_template_has_no_placeholder_left(self, style):
        """Every style fills the template's table slot."""
        template = typst_template(style)
        assert "__TABLE_STYLE__" not in template
        assert "#set table.hline" in template

    def test_typst_zebra_style_shades_alternate_rows(self):
        """Only zebra gives table cells a fill; the other styles leave them clear.

        Checked on the style block rather than the whole template, which uses
        `fill:` for code-block backgrounds and title-block text colour too.
        """
        zebra = _mod.TYPST_TABLE_STYLES["zebra"]
        assert "fill:" in zebra
        assert "calc.even(y)" in zebra
        for style in ("bare", "grid"):
            assert "fill:" not in _mod.TYPST_TABLE_STYLES[style]

    @pytest.mark.parametrize("style", ["grid", "zebra"])
    def test_lua_filter_carries_style(self, style):
        filter_src = lua_table_filter(style)
        assert "__STYLE__" not in filter_src
        assert f'local STYLE = "{style}"' in filter_src

    def test_latex_cmd_adds_filter_only_when_asked(self):
        without = build_latex_cmd("pandoc", "xelatex", "o.pdf", "h.tex", "i.md")
        assert "--lua-filter" not in without
        with_filter = build_latex_cmd(
            "pandoc", "xelatex", "o.pdf", "h.tex", "i.md", "tables.lua"
        )
        assert "--lua-filter" in with_filter
        assert "tables.lua" in with_filter


class TestTableStyleRendering:
    """The three styles must actually draw different things on the page."""

    @skip_no_pandoc
    @skip_no_latex
    @pytest.mark.parametrize("style", TABLE_STYLES)
    def test_latex_table_text_survives(self, tmp_dir, style):
        """Restyling must not lose the table's contents."""
        import fitz

        pdf = _render_table_doc(tmp_dir, "latex", style)
        doc = fitz.open(pdf)
        text = "".join(page.get_text() for page in doc)
        doc.close()
        for cell in ("Feature", "Proportionality", "120 fixed", "Significant"):
            assert cell in text, f"{cell!r} missing from latex/{style} output"

    @skip_no_pandoc
    @skip_no_typst_full
    @pytest.mark.parametrize("style", TABLE_STYLES)
    def test_typst_table_text_survives(self, tmp_dir, style):
        import fitz

        pdf = _render_table_doc(tmp_dir, "typst", style)
        doc = fitz.open(pdf)
        text = "".join(page.get_text() for page in doc)
        doc.close()
        for cell in ("Feature", "Proportionality", "120 fixed", "Significant"):
            assert cell in text, f"{cell!r} missing from typst/{style} output"

    @skip_no_pandoc
    @skip_no_latex
    def test_latex_styles_draw_distinctly(self, tmp_dir):
        """grid adds rules; zebra adds shading; bare adds neither."""
        bare_strokes, bare_fills = _table_marks(
            _render_table_doc(tmp_dir, "latex", "bare")
        )
        grid_strokes, grid_fills = _table_marks(
            _render_table_doc(tmp_dir, "latex", "grid")
        )
        zebra_strokes, zebra_fills = _table_marks(
            _render_table_doc(tmp_dir, "latex", "zebra")
        )
        assert bare_fills == 0
        assert grid_fills == 0
        assert grid_strokes > bare_strokes
        assert zebra_fills >= 2, "expected shading on at least two body rows"

    @skip_no_pandoc
    @skip_no_typst_full
    def test_typst_styles_draw_distinctly(self, tmp_dir):
        bare_strokes, bare_fills = _table_marks(
            _render_table_doc(tmp_dir, "typst", "bare")
        )
        grid_strokes, grid_fills = _table_marks(
            _render_table_doc(tmp_dir, "typst", "grid")
        )
        zebra_strokes, zebra_fills = _table_marks(
            _render_table_doc(tmp_dir, "typst", "zebra")
        )
        assert bare_fills == 0
        assert grid_fills == 0
        assert grid_strokes > bare_strokes
        assert zebra_fills >= 2, "expected shading on at least two body rows"

    @skip_no_pandoc
    @skip_no_latex
    @pytest.mark.parametrize("style", ["grid", "zebra"])
    def test_latex_document_without_tables_still_builds(self, tmp_dir, style):
        """The extra preamble must not break table-free documents."""
        md_path = os.path.join(tmp_dir, f"notables_{style}.md")
        Path(md_path).write_text(
            "# No tables\n\nJust prose.\n\n- one\n- two\n", encoding="utf-8"
        )
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--engine", "latex",
             "--tables", style, md_path],
            capture_output=True, text=True, cwd=str(SCRIPT_DIR),
        )
        assert result.returncode == 0, result.stderr
        assert os.path.exists(os.path.splitext(md_path)[0] + ".pdf")

    @skip_no_pandoc
    @skip_no_latex
    def test_latex_zebra_stripes_survive_a_page_break(self, tmp_dir):
        """A longtable that spans pages keeps alternating rows on page 2."""
        rows = "\n".join(f"| Row {i} | Value {i} |" for i in range(1, 61))
        md_path = os.path.join(tmp_dir, "longtable.md")
        Path(md_path).write_text(
            f"# Long\n\n| Row | Value |\n|-----|-------|\n{rows}\n", encoding="utf-8"
        )
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--engine", "latex",
             "--tables", "zebra", md_path],
            capture_output=True, text=True, cwd=str(SCRIPT_DIR),
        )
        assert result.returncode == 0, result.stderr
        import fitz

        doc = fitz.open(os.path.splitext(md_path)[0] + ".pdf")
        assert doc.page_count >= 2, "test table did not span a page break"
        shaded_per_page = []
        for page in doc:
            count = 0
            for drawing in page.get_drawings():
                fill = drawing.get("fill")
                if drawing["type"] in ("f", "fs") and fill and all(
                    0.85 < c < 0.999 for c in fill
                ):
                    count += len(drawing["items"])
            shaded_per_page.append(count)
        doc.close()
        assert all(c >= 2 for c in shaded_per_page[:2]), (
            f"shading missing after page break: {shaded_per_page}"
        )


# ===================================================================
# 5. Emoji handling
# ===================================================================

EMOJI_DOC = """# Emoji and callouts

> [!warning] Watch out
> A warning callout.

> [!success] All good
> A success callout.

Inline: ✅ ❌ ⚠️ \U0001f4a1 \U0001f41b and a maths-ish ≥ sign.
"""

HAS_EMOJI_FONT = find_emoji_font() is not None


class TestSubstituteEmoji:
    """The pure text-rewriting half of emoji handling."""

    def test_substitutes_when_no_font_covers_them(self):
        """With no emoji font, every mapped character becomes readable text."""
        out = substitute_emoji("Status: ✅ done, ❌ failed, ⚠ careful")
        assert out == "Status: [Y] done, [X] failed, [!] careful"
        for char in EMOJI_TO_TEXT:
            assert char not in out

    def test_keeps_characters_the_font_covers(self):
        """Covered characters survive untouched; uncovered ones still convert."""
        out = substitute_emoji("✅ and ❌", font_covered={"✅"})
        assert out == "✅ and [X]"

    def test_latex_wrap_marks_covered_characters(self):
        """Under xelatex the kept glyphs need \\textfallback around them."""
        out = substitute_emoji(
            "✅ and ❌", font_covered={"✅"}, latex_wrap=True
        )
        assert out == "\\textfallback{✅} and [X]"

    def test_strips_variation_selector(self):
        """U+FE0F would otherwise reach the engine as an unmapped glyph."""
        assert "️" not in substitute_emoji("⚠️ warning")

    def test_untouched_text_passes_through(self):
        assert substitute_emoji("plain ascii text") == "plain ascii text"


class TestFontFallbackHeader:
    def test_declares_textfallback_command(self):
        header = latex_font_fallback_header("Noto Emoji")
        assert r"\newfontfamily\fallbackfont{Noto Emoji}" in header
        assert r"\DeclareTextFontCommand{\textfallback}{\fallbackfont}" in header

    def test_font_charset_of_unknown_font_is_empty_or_set(self):
        """fc-query on a nonsense name must not raise, whatever is installed."""
        assert isinstance(font_charset("NoSuchFontExists12345"), set)


class TestPandocVersionHelpers:
    @skip_no_pandoc
    def test_reports_a_version_for_real_pandoc(self):
        version = pandoc_version("pandoc")
        assert version is not None
        assert version[0] >= 2

    def test_missing_binary_reports_no_version(self):
        assert pandoc_version("/nonexistent/pandoc-binary") is None
        assert pandoc_supports_typst("/nonexistent/pandoc-binary") is False


class TestOptionalPymupdf:
    def test_pdf_page_embed_explains_missing_pymupdf(self, tmp_dir, capsys):
        """pymupdf is optional, so its absence must be a message, not a crash."""
        with mock.patch.object(_mod, "fitz", None):
            result = extract_pdf_page("/some/doc.pdf", 3, tmp_dir)
        assert result is None
        out = capsys.readouterr().out
        assert "requires pymupdf" in out
        assert "pip3 install pymupdf" in out


class TestEmojiRendering:
    """Live-fire: emoji must reach the page as glyphs, or as readable text."""

    def _render(self, tmp_dir, engine, path_prefix=None):
        md_path = os.path.join(tmp_dir, f"emoji_{engine}.md")
        Path(md_path).write_text(EMOJI_DOC, encoding="utf-8")
        env = dict(os.environ)
        if path_prefix:
            env["PATH"] = f"{path_prefix}:{env['PATH']}"
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--engine", engine, md_path],
            capture_output=True, text=True, cwd=str(SCRIPT_DIR), env=env,
        )
        assert result.returncode == 0, f"{engine} failed: {result.stderr}"
        import fitz

        doc = fitz.open(os.path.splitext(md_path)[0] + ".pdf")
        text = "".join(page.get_text() for page in doc)
        doc.close()
        return result.stdout, text

    @pytest.fixture
    def no_emoji_font_path(self, tmp_dir):
        """A PATH entry whose fc-list finds nothing, so no emoji font is picked."""
        shim_dir = os.path.join(tmp_dir, "shim")
        os.makedirs(shim_dir, exist_ok=True)
        shim = os.path.join(shim_dir, "fc-list")
        Path(shim).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(shim, 0o755)
        return shim_dir

    @skip_no_pandoc
    @skip_no_typst_full
    def test_typst_renders_emoji(self, tmp_dir):
        stdout, text = self._render(tmp_dir, "typst")
        if HAS_EMOJI_FONT:
            assert "Using" in stdout and "for emoji" in stdout
            assert "✅" in text, "expected the check glyph on the page"
            assert "[Y]" not in text
        else:
            assert "[Y]" in text

    @skip_no_pandoc
    @skip_no_latex
    def test_latex_renders_emoji(self, tmp_dir):
        stdout, text = self._render(tmp_dir, "latex")
        if HAS_EMOJI_FONT and shutil.which("xelatex"):
            assert "✅" in text, "expected the check glyph on the page"
            assert "[Y]" not in text
        else:
            assert "[Y]" in text

    @skip_no_pandoc
    @skip_no_typst_full
    def test_typst_falls_back_to_text_without_an_emoji_font(
        self, tmp_dir, no_emoji_font_path
    ):
        """With fc-list finding nothing, emoji must degrade to [Y]/[X], not vanish."""
        stdout, text = self._render(tmp_dir, "typst", path_prefix=no_emoji_font_path)
        assert "Substituting emoji with text" in stdout
        assert "[Y]" in text and "[X]" in text
        assert "✅" not in text

    @skip_no_pandoc
    @skip_no_latex
    def test_latex_falls_back_to_text_without_an_emoji_font(
        self, tmp_dir, no_emoji_font_path
    ):
        stdout, text = self._render(tmp_dir, "latex", path_prefix=no_emoji_font_path)
        assert "Substituting emoji with text" in stdout
        assert "[Y]" in text and "[X]" in text
        assert "✅" not in text

    @skip_no_pandoc
    @skip_no_latex
    @pytest.mark.parametrize("style", ["grid", "zebra"])
    def test_emoji_survive_the_table_filter(self, tmp_dir, style):
        """The Lua filter re-renders each table, so emoji markup must survive it.

        Under xelatex the emoji reach pandoc as \\textfallback{...} raw LaTeX
        inside table cells, which the filter's pandoc.write round-trip has to
        preserve.
        """
        md_path = os.path.join(tmp_dir, f"emoji_table_{style}.md")
        Path(md_path).write_text(
            "# Emoji in tables\n\n"
            "| Check | Status |\n|-------|--------|\n"
            "| Build | ✅ passed |\n| Tests | ❌ failed |\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--engine", "latex",
             "--tables", style, md_path],
            capture_output=True, text=True, cwd=str(SCRIPT_DIR),
        )
        assert result.returncode == 0, result.stderr
        import fitz

        doc = fitz.open(os.path.splitext(md_path)[0] + ".pdf")
        text = "".join(page.get_text() for page in doc)
        doc.close()
        assert "Build" in text and "Tests" in text, "table cells lost"
        if HAS_EMOJI_FONT and shutil.which("xelatex"):
            assert "✅" in text and "❌" in text
        else:
            assert "[Y]" in text and "[X]" in text
