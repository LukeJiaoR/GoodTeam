---
name: file-search
description: Locate project files by name or literal text and return file and line references for research, writing, or code changes.
license: CC-BY-SA-4.0
metadata:
  upstream: https://github.com/netresearch/file-search-skill/blob/98652d008d1a5aed66c26dafc01e78b1be84a6cb/skills/file-search/SKILL.md
---

# Search project files

Start with the smallest directory that could answer the question. In a session with native file tools, use file-name matching for discovery, content search for a phrase, and the reader to see the surrounding lines. In a terminal with ripgrep, these examples do the same work.

```sh
rg --files -g '*.csv' -- data
rg -n -F -e 'daily quota' -- docs src
```

Substitute the actual directories and search terms. Ripgrep respects ignore rules and skips hidden and binary files by default. Exit code 1 means the search found no match in that scope. An access error or a truncated listing leaves part of the question open. For a PDF or Office file, search its extracted text and confirm the passage against the source.

Open the matching file before citing it. Give the relative path and line range, or the heading, sheet or row for a document. Include the search scope when reporting that something was absent.

Adapted from File Search Skill, © Netresearch DTT GmbH, under CC BY-SA 4.0. This edition selects local discovery and evidence reporting. The license is included in `LICENSE.txt`.
