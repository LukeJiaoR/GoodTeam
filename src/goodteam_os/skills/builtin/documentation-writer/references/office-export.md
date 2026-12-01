# Deliver editable Word or PowerPoint files

Use an installed Pandoc with the requested writer in `pandoc --list-output-formats`. Work from UTF-8 Markdown with text headings, paragraphs, lists and tables. Use approved local assets and write to the assigned destination. For a deck, choose the heading level that starts a slide. For example, a deck outlined with `##` slide titles uses `--slide-level=2`.

```sh
pandoc --from=markdown --to=docx "$source_md" -o "$output_docx"
pandoc --from=markdown --to=pptx --slide-level=2 "$deck_md" -o "$output_pptx"
```

Generate the requested formats. If the task supplies a template, pass the matching DOCX or PPTX as `--reference-doc`. Reopen each output and compare its headings, slide order, tables and significant text (including non-Latin text) with the source. With the corresponding reader in `pandoc --list-input-formats`, use `pandoc "$output_docx" -t plain` or `pandoc "$output_pptx" -t plain`. Otherwise read paragraphs or slide text with an available Office reader. For a visual layout requirement, also render or open the document and inspect those pages or slides.

The [Pandoc user guide](https://pandoc.org/MANUAL.html) documents slide levels and reference documents.
