#!/usr/bin/env python3
"""
obsidian-to-pdf.py — Convert Obsidian markdown files to high-quality A4 PDF
using pandoc with either a LaTeX or Typst backend.

Usage:
  python3 obsidian-to-pdf.py "filename.md"
  python3 obsidian-to-pdf.py --engine typst "filename.md"
  python3 obsidian-to-pdf.py --engine latex "filename.md"
  python3 obsidian-to-pdf.py --engine auto  "filename.md"   (default)
  python3 obsidian-to-pdf.py --tables grid  "filename.md"

Output: filename.pdf in the same directory as the input file.

Table styles (--tables, default bare):
  bare   Rules above and below the table and under the header row only.
  grid   Interior rules between every row and column as well.
  zebra  Bare rules plus subtle shading on alternate body rows.

Engine selection (--engine auto, the default):
  1. If typst is on PATH and pandoc >= 3.1.7, use Typst. Best emoji support.
  2. Else if xelatex is on PATH, use LaTeX (xelatex).
  3. Else if pdflatex is on PATH, use LaTeX (pdflatex).
  4. Otherwise, error with install suggestions.

Typst output uses the bundled EB Garamond font (fonts/eb-garamond/) and an
OUP-inspired template for clean, classical typesetting.

Resolves Obsidian wikilinks:
  ![[image.png]]              → embedded image
  ![[image.png|caption]]      → embedded image with caption
  ![[file.pdf#page=N]]        → extracted PDF page as image
  ![[file.pdf#page=N|caption]]→ extracted PDF page as image with caption

Optional: pip3 install pymupdf   (only needed for ![[file.pdf#page=N]] embeds)
System deps: pandoc, plus one of: xelatex/pdflatex (brew install --cask mactex)
             or typst (brew install typst)
"""

import argparse
import sys
import os
import re
import shutil
import subprocess
import tempfile

try:
    import fitz  # pymupdf — only needed for ![[file.pdf#page=N]] embeds
except ImportError:
    fitz = None

# Fonts we will look for, best first, to render emoji as glyphs rather than
# substituting text for them. Queried through fontconfig (fc-list).
EMOJI_FONTS = ["Noto Emoji", "Noto Sans Symbols 2"]

# Fallback spellings for when no emoji font covers a character. Callout icons
# come from resolve_callouts(), so most documents hit this path.
EMOJI_TO_TEXT = {
    '✅': '[Y]', '❌': '[X]', '⚠': '[!]', '❗': '[!]', '❓': '[?]',
    'ℹ': '[i]', '≥': '>=',
    '📝': '[note]', '📋': '[summary]', '🔲': '[ ]', '💡': '[tip]',
    '🔴': '[!!]', '🐛': '[bug]', '📖': '[ex]', '💬': '[quote]',
}


def find_emoji_font():
    """Return the name of the best available emoji font, or None."""
    for name in EMOJI_FONTS:
        try:
            result = subprocess.run(
                ['fc-list', name], capture_output=True, text=True, timeout=5,
            )
            if result.stdout.strip():
                return name
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
    return None


def font_charset(font_name):
    """Return the set of codepoints a font covers, queried via fc-query."""
    try:
        path_result = subprocess.run(
            ['fc-match', '--format=%{file}', font_name],
            capture_output=True, text=True, timeout=5,
        )
        font_path = path_result.stdout.strip()
        if not font_path:
            return set()
        result = subprocess.run(
            ['fc-query', '--format=%{charset}', font_path],
            capture_output=True, text=True, timeout=5,
        )
        cps = set()
        for part in result.stdout.split():
            part = part.strip()
            if not part:
                continue
            if '-' in part:
                lo, hi = part.split('-', 1)
                for c in range(int(lo, 16), int(hi, 16) + 1):
                    cps.add(c)
            else:
                try:
                    cps.add(int(part, 16))
                except ValueError:
                    pass
        return cps
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return set()


def substitute_emoji(text, font_covered=None, latex_wrap=False):
    """Replace emoji with text. Characters in font_covered are kept or LaTeX-wrapped."""
    text = text.replace('️', '')
    if font_covered is None:
        font_covered = set()
    for char, replacement in EMOJI_TO_TEXT.items():
        if char in font_covered:
            if latex_wrap:
                text = text.replace(char, r'\textfallback{' + char + '}')
            continue
        text = text.replace(char, replacement)
    return text


def latex_font_fallback_header(font_name):
    """Declare \\textfallback{...}, which typesets its argument in font_name.

    Needs fontspec, so this is only usable under xelatex (or lualatex).
    """
    return (
        r'\newfontfamily\fallbackfont{' + font_name + r'}[Scale=MatchLowercase]'
        '\n'
        r'\DeclareTextFontCommand{\textfallback}{\fallbackfont}'
        '\n'
    )


def find_file_in_vault(filename, vault_root):
    """Recursively search for a file in the vault directory."""
    for dirpath, dirnames, filenames in os.walk(vault_root):
        # Skip hidden directories
        dirnames[:] = [d for d in dirnames if not d.startswith('.')]
        if filename in filenames:
            return os.path.join(dirpath, filename)
    return None


def extract_pdf_page(pdf_path, page_num, temp_dir, dpi=250):
    """Extract a page from a PDF as a PNG image, return path to the PNG."""
    if fitz is None:
        print(f"  ERROR: ![[{os.path.basename(pdf_path)}#page={page_num}]] requires pymupdf.")
        print(f"         Install with: pip3 install pymupdf")
        return None
    try:
        doc = fitz.open(pdf_path)
        if page_num < 1 or page_num > len(doc):
            print(f"  WARNING: Page {page_num} out of range for {pdf_path} (has {len(doc)} pages)")
            doc.close()
            return None
        page = doc[page_num - 1]
        zoom = dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=mat)

        # Save to temp directory
        base = os.path.splitext(os.path.basename(pdf_path))[0]
        png_path = os.path.join(temp_dir, f"{base}_page{page_num}.png")
        pix.save(png_path)
        doc.close()
        return png_path
    except Exception as e:
        print(f"  WARNING: Failed to extract page {page_num} from {pdf_path}: {e}")
        return None


def resolve_wikilinks(md_text, vault_root, temp_dir):
    """Replace Obsidian ![[...]] wikilinks with standard markdown image syntax."""
    # Pattern: ![[filename#page=N|caption]] with optional #page=N and |caption
    pattern = r'!\[\[([^\]|#]+?)(?:#page=(\d+))?(?:\|([^\]]*?))?\]\]'
    resolved_count = 0

    def replace_match(m):
        nonlocal resolved_count
        filename = m.group(1).strip()
        page_num = m.group(2)
        caption = m.group(3) or ""

        if page_num:
            # PDF page extraction
            pdf_path = find_file_in_vault(filename, vault_root)
            if not pdf_path:
                print(f"  WARNING: Could not find {filename} in vault")
                return f'[Missing: {filename}#page={page_num}]'
            png_path = extract_pdf_page(pdf_path, int(page_num), temp_dir)
            if not png_path:
                return f'[Failed to extract: {filename}#page={page_num}]'
            resolved_count += 1
            return f'![{caption}]({png_path})'
        else:
            # Image embed
            image_path = find_file_in_vault(filename, vault_root)
            if not image_path:
                print(f"  WARNING: Could not find {filename} in vault")
                return f'[Missing: {filename}]'
            resolved_count += 1
            return f'![{caption}]({image_path})'

    result = re.sub(pattern, replace_match, md_text)

    # Strip regular wikilinks to plain text (not embeds — those are handled above)
    # [[page]] → page, [[page|alias]] → alias, [[page#section]] → page > section
    def strip_wikilink(m):
        target = m.group(1)
        alias = m.group(2)
        if alias:
            return alias
        # Strip #section and #^block suffixes, show as "page > section" if present
        if '#' in target:
            page, fragment = target.split('#', 1)
            fragment = fragment.lstrip('^')
            return f"{page} > {fragment}" if page else fragment
        return target

    result = re.sub(r'\[\[([^\]|]+?)(?:\|([^\]]*?))?\]\]', strip_wikilink, result)

    return result, resolved_count


def resolve_callouts(md_text):
    """Convert Obsidian callout syntax to styled markdown blockquotes.

    Transforms:
        > [!warning] Title
        > Body text

    Into:
        > **⚠️ Warning: Title**
        >
        > Body text
    """
    callout_icons = {
        'note': '📝', 'abstract': '📋', 'summary': '📋', 'tldr': '📋',
        'info': 'ℹ️', 'todo': '🔲', 'tip': '💡', 'hint': '💡',
        'important': '❗', 'success': '✅', 'check': '✅', 'done': '✅',
        'question': '❓', 'help': '❓', 'faq': '❓',
        'warning': '⚠️', 'caution': '⚠️', 'attention': '⚠️',
        'failure': '❌', 'fail': '❌', 'missing': '❌',
        'danger': '🔴', 'error': '🔴', 'bug': '🐛',
        'example': '📖', 'quote': '💬', 'cite': '💬',
    }

    lines = md_text.split('\n')
    output = []
    for line in lines:
        m = re.match(r'^>\s*\[!(\w+)\]\s*(.*)', line)
        if m:
            callout_type = m.group(1).lower()
            title = m.group(2).strip()
            icon = callout_icons.get(callout_type, '📝')
            label = callout_type.capitalize()
            if title:
                output.append(f'> **{icon} {label}: {title}**')
            else:
                output.append(f'> **{icon} {label}**')
            output.append('>')
        else:
            output.append(line)
    return '\n'.join(output)


def ensure_list_spacing(md_text):
    """Ensure blank lines before list items so pandoc recognises them as lists.

    Pandoc (especially with +hard_line_breaks) needs a blank line before the
    first list item. Without it, numbered/bulleted items render as plain text.
    """
    lines = md_text.split('\n')
    output = []
    for i, line in enumerate(lines):
        if i > 0:
            prev = lines[i - 1].strip()
            curr = line.strip()
            # If current line starts a list item and previous line is non-empty
            # and not itself a list item, insert a blank line
            is_list_start = (
                re.match(r'^\d+\.\s', curr) or
                re.match(r'^[-*+]\s', curr)
            )
            prev_is_list = (
                re.match(r'^\d+\.\s', prev) or
                re.match(r'^[-*+]\s', prev)
            )
            if is_list_start and prev and not prev_is_list:
                output.append('')
        output.append(line)
    return '\n'.join(output)


def find_tool(names):
    """Find the first available tool from a list of names."""
    for name in names:
        path = shutil.which(name)
        if path:
            return path
    return None


def detect_engine(engine_arg, typst_supported=True):
    """Detect which PDF engine to use.

    Args:
        engine_arg: One of 'auto', 'latex', 'typst'.
        typst_supported: Whether the available pandoc is new enough to emit
            Typst (>= 3.1.7). Only consulted for 'auto'; an explicit
            '--engine typst' is checked separately so the user gets a hard
            error rather than a silent fall back to LaTeX.

    Returns:
        Tuple of (engine_type, engine_name) where engine_type is 'latex' or
        'typst', and engine_name is the specific binary name (e.g. 'xelatex',
        'pdflatex', 'typst').

    Raises:
        SystemExit: If the requested engine is not available.
    """
    if engine_arg == "latex":
        path = find_tool(["xelatex", "pdflatex"])
        if not path:
            print("ERROR: No LaTeX engine found (looked for xelatex, pdflatex).")
            print("  Install with: brew install --cask mactex")
            sys.exit(1)
        return "latex", os.path.basename(path)

    if engine_arg == "typst":
        path = shutil.which("typst")
        if not path:
            print("ERROR: typst not found.")
            print("  Install with: brew install typst")
            sys.exit(1)
        return "typst", "typst"

    # auto: try Typst first (best emoji coverage), then LaTeX
    typst_path = shutil.which("typst")
    if typst_path and typst_supported:
        return "typst", "typst"

    latex_path = find_tool(["xelatex", "pdflatex"])
    if latex_path:
        return "latex", os.path.basename(latex_path)

    if typst_path:
        # Typst is installed but this pandoc cannot drive it, and there is no
        # LaTeX to fall back to.
        print("ERROR: typst found, but Typst output requires pandoc >= 3.1.7.")
        print("  Update with:          brew install pandoc")
        print("  Or install LaTeX:     brew install --cask mactex")
        sys.exit(1)

    print("ERROR: No PDF engine found (looked for typst, xelatex, pdflatex).")
    print("  Easy option:         brew install typst")
    print("  Full-featured option: brew install --cask mactex")
    sys.exit(1)


TYPST_MIN_PANDOC = (3, 1, 7)


def pandoc_version(pandoc_path="pandoc"):
    """Return pandoc's version as a tuple, or None if it cannot be determined."""
    try:
        result = subprocess.run(
            [pandoc_path, "--version"], capture_output=True, text=True
        )
    except OSError:
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    first_line = result.stdout.splitlines()[0]  # e.g. "pandoc 3.5.0"
    version_str = first_line.split()[-1]
    try:
        # Strip non-numeric suffixes like "-rc1" from version components
        return tuple(
            int(re.match(r'(\d+)', x).group(1)) for x in version_str.split(".")
        )
    except (AttributeError, ValueError):
        return None


def pandoc_supports_typst(pandoc_path="pandoc"):
    """Return True if pandoc is new enough to emit Typst. Never exits.

    Used by auto-detection, which should quietly prefer LaTeX rather than
    fail when pandoc is too old.
    """
    version = pandoc_version(pandoc_path)
    return version is not None and version >= TYPST_MIN_PANDOC


def check_pandoc_version_for_typst(pandoc_path="pandoc"):
    """Verify pandoc >= 3.1.7 for Typst support.

    Args:
        pandoc_path: Path to the pandoc binary (default: "pandoc").

    Raises:
        SystemExit: If pandoc version is too old.
    """
    version = pandoc_version(pandoc_path)
    if version is None:
        print("ERROR: Could not determine pandoc version.")
        print("  Install or update with: brew install pandoc")
        sys.exit(1)
    if version < TYPST_MIN_PANDOC:
        found = ".".join(str(p) for p in version)
        print(
            f"ERROR: Typst output requires pandoc >= 3.1.7 (found {found})."
        )
        print("  Update with: brew install pandoc")
        sys.exit(1)


TABLE_STYLES = ("bare", "grid", "zebra")

LATEX_HEADER = r"""\usepackage{graphicx}
\usepackage{ragged2e}
\makeatletter
\def\maxwidth{\ifdim\Gin@nat@width>\linewidth\linewidth\else\Gin@nat@width\fi}
\makeatother
\setkeys{Gin}{width=\maxwidth,keepaspectratio}
\AtBeginDocument{\RaggedRight}
\usepackage{enumitem}
\setlist[itemize]{leftmargin=2em, itemsep=0.3em}
\setlist[enumerate]{leftmargin=2em, itemsep=0.3em}
\setlist[itemize,2]{leftmargin=1.5em}
\setlist[enumerate,2]{leftmargin=1.5em}
\setlist[itemize,3]{leftmargin=1.5em}
\setlist[enumerate,3]{leftmargin=1.5em}
\usepackage{etoolbox}
\AtBeginEnvironment{longtable}{\fontsize{10pt}{12pt}\selectfont}
"""

# When the Lua table filter is active it replaces every Table in the AST with a
# raw LaTeX block, so pandoc's writer no longer sees a table and omits the
# preamble it normally emits for one. This is that preamble, copied from the
# output of `pandoc -t latex --standalone` on a document containing a table
# (pandoc 3.10.1), so the raw blocks still compile.
LATEX_TABLE_PREAMBLE = r"""\usepackage{longtable,booktabs,array}
\usepackage{caption}
\captionsetup[table]{skip=6pt}
\newcounter{none} % for unnumbered tables
\usepackage{calc} % for calculating minipage widths
\usepackage{etoolbox}
\makeatletter
\patchcmd\longtable{\par}{\if@noskipsec\mbox{}\fi\par}{}{}
\makeatother
\IfFileExists{footnotehyper.sty}{\usepackage{footnotehyper}}{\usepackage{footnote}}
\makesavenoteenv{longtable}
"""

# colortbl gives us \rowcolor and \arrayrulecolor. Loading it directly rather
# than via xcolor's [table] option avoids an option clash: pandoc's default
# template has already loaded xcolor by the time header-includes is read.
LATEX_GRID_HEADER = r"""\usepackage{colortbl}
\arrayrulecolor{black!45}
\renewcommand{\arraystretch}{1.25}
"""

LATEX_ZEBRA_HEADER = r"""\usepackage{colortbl}
"""

# Lua filter: re-render each table to LaTeX ourselves so we can restyle the
# longtable pandoc produces. __STYLE__ is replaced with the chosen style.
LUA_TABLE_FILTER = r"""-- Table styling filter for obsidian-to-pdf (LaTeX output).
local STYLE = "__STYLE__"
local SHADE = "black!5"

local function split_lines(s)
  local lines = {}
  for line in s:gmatch("([^\n]*)\n") do
    lines[#lines + 1] = line
  end
  local tail = s:match("([^\n]*)$")
  if tail ~= "" then
    lines[#lines + 1] = tail
  end
  return lines
end

-- Add a vertical rule between (but not around) the columns of a longtable
-- preamble. Pandoc emits either "@{}lll@{}" or, when it has computed explicit
-- widths, "@{}\n  >{\raggedright\arraybackslash}p{...}\n  ...@{}".
local function interior_rules(spec)
  local body = spec:gsub("@{}", "")
  if body:find(">", 1, true) then
    local seen = 0
    body = body:gsub(">", function()
      seen = seen + 1
      return seen == 1 and ">" or "|>"
    end)
  else
    body = body:gsub("[lcr]", "|%0"):gsub("^|", "")
  end
  return "@{}" .. body .. "@{}"
end

local function style_grid(tex)
  tex = tex:gsub("(\\begin{longtable}%[%]){(.-)@{}}", function(head, spec)
    return head .. "{" .. interior_rules(spec) .. "}"
  end)
  -- Uniform \hline everywhere instead of booktabs' three weights: one after
  -- every row (added below) plus one at the very top.
  tex = tex:gsub("\\toprule\\noalign{}", "\\hline\\noalign{}")
  tex = tex:gsub("\\midrule\\noalign{}\n", "")
  tex = tex:gsub("\\bottomrule\\noalign{}\n", "")
  tex = tex:gsub("\\\\\n", "\\\\\n\\hline\n")
  return tex
end

local function style_zebra(tex)
  local out, in_body, at_row_start, rownum = {}, false, false, 0
  for _, line in ipairs(split_lines(tex)) do
    if line:find("\\endlastfoot", 1, true) then
      in_body, at_row_start, rownum = true, true, 0
    elseif line:find("\\end{longtable}", 1, true) then
      in_body, at_row_start = false, false
    elseif in_body then
      if at_row_start then
        rownum = rownum + 1
        if rownum % 2 == 0 then
          line = "\\rowcolor{" .. SHADE .. "}" .. line
        end
        at_row_start = false
      end
      -- A body row can wrap over several lines; it ends at the line with \\.
      if line:match("\\\\%s*$") then
        at_row_start = true
      end
    end
    out[#out + 1] = line
  end
  return table.concat(out, "\n")
end

function Table(tbl)
  local tex = pandoc.write(pandoc.Pandoc({tbl}), "latex")
  if STYLE == "grid" then
    tex = style_grid(tex)
  elseif STYLE == "zebra" then
    tex = style_zebra(tex)
  end
  return pandoc.RawBlock("latex", tex)
end
"""

TYPST_TEMPLATE = r"""// OUP-inspired Typst template for obsidian-to-pdf
// Uses EB Garamond for a classical serif look

#set page(
  paper: "a4",
  margin: (left: 3.5cm, right: 3.5cm, top: 3cm, bottom: 3cm),
  header: context {
    if counter(page).get().first() > 1 [
      #set text(font: "EB Garamond", size: 9pt)
      $if(title)$#smallcaps[$title$]
      #v(-2pt)
      #line(length: 100%, stroke: 0.4pt + rgb("#999999"))$endif$
    ]
  },
  numbering: "1",
)

#set text(
  font: ("EB Garamond", "Noto Emoji", "Noto Sans Symbols2"),
  size: 12pt,
  lang: "en",
)

#set par(
  justify: false,
  leading: 0.65em,
)

// Heading hierarchy — all EB Garamond SemiBold, sized proportionally
#show heading.where(level: 1): it => {
  set text(size: 20pt, weight: 600)
  v(0.5em)
  it.body
  v(0.3em)
}

#show heading.where(level: 2): it => {
  set text(size: 16pt, weight: 600)
  v(0.4em)
  it.body
  v(0.25em)
}

#show heading.where(level: 3): it => {
  set text(size: 13pt, weight: 600)
  v(0.3em)
  it.body
  v(0.2em)
}

#show heading.where(level: 4): it => {
  set text(size: 12pt, weight: 600, style: "italic")
  v(0.2em)
  it.body
  v(0.15em)
}

// Lists: 2em indent, compact spacing
#set list(indent: 2em, body-indent: 0.5em, spacing: 0.4em)
#set enum(indent: 2em, body-indent: 0.5em, spacing: 0.4em)

// Blockquotes: left bar + indentation (visually distinct from tables)
#show quote.where(block: true): it => {
  block(above: 0.8em, below: 0.8em, pad(left: 1.5em,
    block(stroke: (left: 2pt + rgb("#cccccc")), inset: (left: 1em, y: 0.4em), it.body)
  ))
}

// Code blocks: light grey background, monospace at 10pt
#show raw.where(block: true): it => {
  set text(size: 10pt)
  block(
    width: 100%,
    fill: rgb("#f5f5f5"),
    inset: 8pt,
    radius: 3pt,
    it,
  )
}

#show raw.where(block: false): set text(size: 10pt)

// Tables: 10pt, compact, minimal style (matching LaTeX booktabs look)
#show table: set text(size: 10pt)
#set table(
  stroke: none,
  inset: (x: 0.5em, y: 0.35em),
  align: left,
)
// Override pandoc's center-aligned figure wrapper and per-column auto align
#show figure.where(kind: table): set figure.caption(position: bottom)
#show figure.where(kind: table): set align(center)
#show table.cell: set align(left)
#show table.cell.where(y: 0): it => {
  set text(weight: "regular")
  it
}
__TABLE_STYLE__

// Images: use natural size (Typst already constrains to container width)

// Horizontal rule (pandoc emits #horizontalrule for ---)
#let horizontalrule = line(length: 100%, stroke: 0.5pt + rgb("#cccccc"))

// Title block with date (matching pandoc's LaTeX \maketitle)
$if(title)$
#align(center)[
  #text(size: 20pt, weight: 600)[$title$]
  $if(date)$
  #v(0.3em)
  #text(size: 11pt, fill: rgb("#555555"))[$date$]
  $endif$
  $if(author)$
  #v(0.2em)
  #text(size: 11pt, fill: rgb("#555555"))[$author$]
  $endif$
]
#v(1em)
$endif$

$body$
"""

# Substituted into TYPST_TEMPLATE at __TABLE_STYLE__. Pandoc emits
# table.hline() after the header row, so its default stroke is set here too.
TYPST_TABLE_STYLES = {
    # Booktabs look: heavy rule above and below the table, thin under the
    # header. The per-cell bottom rule is only visible on the last row because
    # the cell below declares top: 0pt.
    "bare": r"""#set table.hline(stroke: 0.5pt)
#set table(
  stroke: (x, y) => (
    left: 0pt, right: 0pt,
    top: if y == 0 { 1.2pt } else { 0pt },
    bottom: 1.2pt,
  ),
)""",
    # Interior grid: a rule between every row and between every column, but no
    # rules down the outer edges (matching the LaTeX grid style).
    "grid": r"""#set table.hline(stroke: 0.5pt + rgb("#999999"))
#set table(
  stroke: (x, y) => (
    left: if x > 0 { 0.5pt + rgb("#999999") } else { 0pt },
    right: 0pt,
    top: 0.5pt + rgb("#999999"),
    bottom: 0.5pt + rgb("#999999"),
  ),
)""",
    # Bare rules plus shading on every second body row (y: 0 is the header).
    "zebra": r"""#set table.hline(stroke: 0.5pt)
#set table(
  stroke: (x, y) => (
    left: 0pt, right: 0pt,
    top: if y == 0 { 1.2pt } else { 0pt },
    bottom: 1.2pt,
  ),
  fill: (x, y) => if y > 0 and calc.even(y) { rgb("#f2f2f2") },
)""",
}


def typst_template(table_style):
    """Return the Typst template with the chosen table style substituted in."""
    return TYPST_TEMPLATE.replace("__TABLE_STYLE__", TYPST_TABLE_STYLES[table_style])


def latex_header(table_style):
    """Return the LaTeX header-includes for the chosen table style."""
    header = LATEX_HEADER
    if table_style == "grid":
        header += LATEX_TABLE_PREAMBLE + LATEX_GRID_HEADER
    elif table_style == "zebra":
        header += LATEX_TABLE_PREAMBLE + LATEX_ZEBRA_HEADER
    return header


def lua_table_filter(table_style):
    """Return the Lua table filter source for the chosen table style."""
    return LUA_TABLE_FILTER.replace("__STYLE__", table_style)


def mermaid_filter_args():
    """Return pandoc filter args for Mermaid diagrams if available."""
    if shutil.which("mermaid-filter"):
        return ["--filter", "mermaid-filter"]
    if shutil.which("mmdc"):
        # mmdc is the Mermaid CLI; mermaid-filter wraps it for pandoc
        # Without mermaid-filter, we can't use it directly
        pass
    return []


def build_latex_cmd(pandoc, engine_name, output_path, header_path, md_path,
                    table_filter_path=None):
    """Build the pandoc command for LaTeX output."""
    cmd = [
        pandoc,
        "-f", "markdown+hard_line_breaks",
        "-o", output_path,
        f"--pdf-engine={engine_name}",
        "-V", "geometry:a4paper",
        "-V", "geometry:left=3.5cm,right=3.5cm,top=3cm,bottom=3cm",
        "-V", "fontsize=12pt",
        "--standalone",
        f"--include-in-header={header_path}",
    ]
    if table_filter_path:
        cmd.extend(["--lua-filter", table_filter_path])
    cmd.extend(mermaid_filter_args())
    cmd.append(md_path)
    return cmd


def build_typst_cmd(pandoc, output_path, template_path, font_dir, md_path):
    """Build the pandoc command for Typst output."""
    cmd = [
        pandoc,
        "-f", "markdown+hard_line_breaks",
        "-t", "typst",
        f"--template={template_path}",
        "--pdf-engine-opt=--font-path",
        f"--pdf-engine-opt={font_dir}",
        "-o", output_path,
    ]
    cmd.extend(mermaid_filter_args())
    cmd.append(md_path)
    return cmd


def parse_args(argv=None):
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Convert Obsidian markdown files to high-quality A4 PDF.",
    )
    parser.add_argument(
        "input_file",
        help="Path to the Obsidian markdown file to convert.",
    )
    parser.add_argument(
        "--engine",
        choices=["typst", "latex", "auto"],
        default="auto",
        help="PDF engine to use (default: auto — tries Typst first, then LaTeX).",
    )
    parser.add_argument(
        "--tables",
        choices=list(TABLE_STYLES),
        default="bare",
        help=(
            "Table style (default: bare — rules above, below and under the "
            "header only). 'grid' adds interior rules between every row and "
            "column; 'zebra' shades alternate body rows."
        ),
    )
    return parser.parse_args(argv)


def main():
    args = parse_args()
    input_path = args.input_file

    # Resolve to absolute path
    if not os.path.isabs(input_path):
        input_path = os.path.join(os.getcwd(), input_path)

    if not os.path.exists(input_path):
        print(f"ERROR: File not found: {input_path}")
        sys.exit(1)

    # Check pandoc
    pandoc = find_tool(["pandoc"])
    if not pandoc:
        print("ERROR: pandoc not found. Install with: brew install pandoc")
        sys.exit(1)

    # Detect engine. Auto-detection needs to know whether this pandoc can
    # drive Typst so it can fall back to LaTeX instead of failing.
    engine, engine_name = detect_engine(
        args.engine, typst_supported=pandoc_supports_typst(pandoc)
    )

    # An explicitly requested Typst run should fail loudly, not fall back
    if engine == "typst" and args.engine == "typst":
        check_pandoc_version_for_typst(pandoc)

    reason = "auto-detected" if args.engine == "auto" else "explicitly selected"
    print(f"Using PDF engine: {engine_name} ({reason})")
    print(f"Table style: {args.tables}")

    # Vault root = directory containing the md file
    vault_root = os.path.dirname(os.path.abspath(input_path))
    output_path = os.path.splitext(input_path)[0] + '.pdf'
    basename = os.path.basename(input_path)

    print(f"Converting: {basename}")
    print(f"Vault root: {vault_root}")

    # Read markdown
    with open(input_path, 'r', encoding='utf-8') as f:
        md_text = f.read()

    # Create temp directory for extracted PDF pages, header/template files
    temp_dir = tempfile.mkdtemp(prefix="obsidian-pdf-")
    try:
        # Resolve wikilinks
        print("Resolving wikilinks...")
        md_text, resolved_count = resolve_wikilinks(md_text, vault_root, temp_dir)
        print(f"  Resolved {resolved_count} image(s)")

        # Convert Obsidian callouts to styled blockquotes
        md_text = resolve_callouts(md_text)

        # Ensure blank lines before lists for proper pandoc parsing
        md_text = ensure_list_spacing(md_text)

        # Handle emoji/symbol font compatibility. Typst can use a fallback
        # font directly; LaTeX only can under xelatex, which has fontspec.
        emoji_font = find_emoji_font()
        use_font_fallback = bool(emoji_font) and (
            engine == "typst" or (engine == "latex" and engine_name == "xelatex")
        )
        if use_font_fallback:
            charset = font_charset(emoji_font)
            font_covered = {c for c in EMOJI_TO_TEXT if ord(c) in charset}
            md_text = substitute_emoji(
                md_text, font_covered=font_covered, latex_wrap=(engine == "latex"),
            )
            covered = len(font_covered)
            total = len(EMOJI_TO_TEXT)
            print(f"  Using {emoji_font} for emoji ({covered}/{total} characters)")
        else:
            md_text = substitute_emoji(md_text)
            print("  Substituting emoji with text (install Noto Emoji for native rendering)")

        # Write processed markdown to a temp file
        md_path = os.path.join(temp_dir, "input.md")
        with open(md_path, 'w', encoding='utf-8') as f:
            f.write(md_text)

        # Build engine-specific command
        if engine == "typst":
            # Write Typst template to temp file
            template_path = os.path.join(temp_dir, "template.typst")
            with open(template_path, 'w') as f:
                f.write(typst_template(args.tables))

            font_dir = os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "fonts",
            )
            cmd = build_typst_cmd(pandoc, output_path, template_path, font_dir, md_path)
        else:
            # Write LaTeX header-includes to a temp file
            header_path = os.path.join(temp_dir, "header.tex")
            header_content = latex_header(args.tables)
            if use_font_fallback:
                header_content += latex_font_fallback_header(emoji_font)
            with open(header_path, 'w') as f:
                f.write(header_content)
            # Restyling a longtable means rewriting it, which needs a filter
            filter_path = None
            if args.tables != "bare":
                filter_path = os.path.join(temp_dir, "tables.lua")
                with open(filter_path, 'w') as f:
                    f.write(lua_table_filter(args.tables))
            cmd = build_latex_cmd(
                pandoc, engine_name, output_path, header_path, md_path, filter_path
            )

        print(f"Running pandoc...")
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=vault_root,
        )

        if result.returncode != 0:
            print(f"ERROR: pandoc failed (exit code {result.returncode})")
            if result.stderr:
                print(result.stderr)
            sys.exit(1)

        if result.stderr:
            # pandoc warnings (non-fatal)
            print(f"  Warnings: {result.stderr.strip()}")

        file_size = os.path.getsize(output_path)
        print(f"SUCCESS: {output_path}")
        print(f"  Size: {file_size / 1024 / 1024:.1f} MB ({file_size / 1024:.0f} KB)")

    finally:
        # Clean up temp directory
        shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == '__main__':
    main()
