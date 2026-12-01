---
name: markitdown
description: Read local Office files and PDFs, including scanned pages with OCR, and cite the page, section or cell behind a finding.
license: MIT
metadata:
  ocr-dependencies: OCRmyPDF, Tesseract with the source language packs, and a page-aware PDF reader such as Poppler
  upstream: https://github.com/K-Dense-AI/scientific-agent-skills/blob/4c84072e38c381581b8217a314211d24cc20a4d3/skills/markitdown/SKILL.md
  converter: https://github.com/microsoft/markitdown/tree/ed178952a6672abdfd35b5f9e76a80b6cefc086e
---

# Read source documents

Check whether the task already supplies extracted text. Keep its source filename and any truncation notice. Read plain text, Markdown, and CSV directly. When a local Office file or PDF needs conversion, use Microsoft MarkItDown if the assigned environment has it and the converter for that format.

```python
from markitdown import MarkItDown

converter = MarkItDown(enable_plugins=False)
result = converter.convert_local("materials/brief.docx")
print(result.markdown)
```

The local CLI equivalent is `markitdown ./materials/brief.docx`. This package's `requirements.txt` lists the converter version and format extras for environment setup. For a missing dependency, use an available local reader such as Pandoc for Word, pdftotext for a text PDF, or openpyxl for Excel. A Worker with only file-reading tools can use a supplied extract. If the necessary text remains inaccessible, identify the file and the part of the task it prevents.

Anchor each finding to a heading, sheet and row, or a page verified in the original. For numerical comparisons, check the column labels, units and relevant cells in the workbook. A Markdown conversion can lose page boundaries, formulas, charts and layout. For a scan or a PDF with both text and image pages, use [the page OCR procedure](references/scanned-pdf.md).

Adapted from K-Dense's MIT-licensed MarkItDown Skill for local document work. The upstream Skill license is included in `LICENSE.txt`.
