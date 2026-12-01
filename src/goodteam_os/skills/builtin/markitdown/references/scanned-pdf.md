# Read scanned pages with source page numbers

Check the source page that contains the requested information. If its text layer already supplies the passage, cite that page directly. For image pages, use an available local OCRmyPDF with Tesseract and the document's language data. Pick from `tesseract --list-langs`. Simplified Chinese uses `chi_sim`, traditional Chinese uses `chi_tra`, and a bilingual page can use e.g. `chi_sim+eng`.

Choose a fresh searchable PDF path in authorized scratch space. Keep the original for visual comparison. For a PDF containing both digital and image-only pages:

```sh
ocrmypdf --skip-text --output-type pdf -l "$languages" "$source_pdf" "$searchable_pdf"
pdftotext -f "$page" -l "$page" -layout "$searchable_pdf" -
```

Use one-based PDF page numbers. Read each cited page from the output PDF with Poppler's `pdftotext` or a page-aware PDF reader. OCRmyPDF's sidecar omits existing digital text. A page with a digital header and an image body may be skipped by `--skip-text`. If the requested passage is still missing, render and inspect that page or OCR its image separately. Check consequential names, dates and amounts against the original image and mark uncertain characters. Cite the original filename and page.

See the [OCRmyPDF cookbook](https://ocrmypdf.readthedocs.io/en/latest/cookbook.html) for language packs, page modes and sidecars.
