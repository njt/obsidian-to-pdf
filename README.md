# obsidian-to-pdf

Convert Obsidian markdown files to high-quality A4 PDFs, with full support for Obsidian's `![[wikilink]]` image syntax.

## The problem

Obsidian uses `![[filename]]` wikilinks to embed images and other files. No existing tool we found handles these wikilinks when converting to PDF — pandoc ignores them, and Obsidian's built-in PDF export offers limited control over layout and typography. If your notes embed images, diagrams, or pages from other PDFs using wikilinks, you're stuck with either broken output or manual conversion.

## What this does

A single Python script that:

- Resolves `![[image.png]]` and `![[image.png|caption]]` wikilinks by searching your vault for the referenced file
- Extracts individual pages from embedded PDFs (`![[file.pdf#page=3]]`) and renders them as high-resolution images
- Fixes pandoc list-spacing quirks so numbered and bulleted lists render correctly
- Produces a clean A4 PDF via pandoc with either **LaTeX** or **Typst** as the PDF engine
- Typst output uses the bundled **EB Garamond** font and an OUP-inspired template for classical serif typesetting

## Usage

```bash
python3 obsidian-to-pdf.py "My Note.md"
```

Output: `My Note.pdf` in the same directory.

### Engine selection

By default (`--engine auto`), the script auto-detects the best available engine:

1. **Typst** — preferred when installed: best emoji support, lightweight (~30 MB vs ~4 GB for LaTeX), fast compilation. Needs pandoc >= 3.1.7; if yours is older, auto mode quietly falls back to LaTeX rather than failing.
2. **LaTeX** (xelatex, then pdflatex)

You can force a specific engine:

```bash
python3 obsidian-to-pdf.py --engine typst "My Note.md"
python3 obsidian-to-pdf.py --engine latex "My Note.md"
```

Unlike auto mode, `--engine typst` with an old pandoc is a hard error — if you asked for Typst by name, you should hear about it rather than silently get LaTeX.

### Emoji

Obsidian callouts render with an icon (⚠️ for `[!warning]`, ✅ for `[!success]`, and so on), and notes often contain emoji directly. Neither EB Garamond nor a stock LaTeX font has those glyphs, so the script looks for an emoji font via fontconfig — **Noto Emoji**, then **Noto Sans Symbols 2**:

- **Font found** — the glyphs are rendered from it. Typst uses it through the template's font list; xelatex through a `\textfallback` command backed by `fontspec`.
- **No font, or pdflatex** — emoji degrade to readable text instead of vanishing: `✅` → `[Y]`, `❌` → `[X]`, `⚠️` → `[!]`, `💡` → `[tip]`.

Either way the script says which path it took. To get glyphs:

```bash
brew install fontconfig
brew install --cask font-noto-emoji
```

### Table styles

`--tables` controls how tables are ruled. It works the same way for both engines:

| Style | What you get |
|-------|--------------|
| `bare` (default) | Rules above and below the table and under the header row — nothing else |
| `grid` | Interior rules between every row and between every column as well |
| `zebra` | Bare rules, plus subtle shading on alternate body rows |

```bash
python3 obsidian-to-pdf.py --tables grid "My Note.md"
python3 obsidian-to-pdf.py --tables zebra "My Note.md"
```

`bare` renders exactly as previous versions did, so nothing changes unless you ask for it.

To see the styles side by side across both engines:

```bash
python3 compare_engines.py --tables grid
```

## Requirements

**System dependencies:**

- [pandoc](https://pandoc.org/installing.html) — `brew install pandoc`
- At least one PDF engine:
  - **Typst** (easy, lightweight) — `brew install typst` — requires pandoc >= 3.1.7
  - **LaTeX** (full-featured) — `brew install --cask mactex` — provides xelatex and pdflatex

**Optional:**

- `pip3 install pymupdf` — only needed for `![[file.pdf#page=N]]` embeds. Without it, everything else still works and those embeds report what to install.
- `brew install fontconfig` and `brew install --cask font-noto-emoji` — for emoji as glyphs rather than `[Y]`/`[X]` text. See [Emoji](#emoji) above.

### Bundled font

The repository includes **EB Garamond** (SIL Open Font License) in `fonts/eb-garamond/`. This font is used automatically by the Typst engine for elegant serif output. No manual font installation is needed. LaTeX output is unaffected and uses whatever fonts your LaTeX distribution provides.

## Wikilink syntax supported

| Syntax | Result |
|---|---|
| `![[image.png]]` | Embedded image |
| `![[image.png\|caption]]` | Embedded image with caption |
| `![[file.pdf#page=3]]` | Page 3 of PDF rendered as image |
| `![[file.pdf#page=3\|caption]]` | PDF page with caption |

The script searches recursively from the markdown file's directory (treating it as the vault root), skipping hidden directories.

## Licence

MIT

EB Garamond font files are licensed under the [SIL Open Font License](fonts/eb-garamond/OFL.txt).
