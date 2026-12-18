# MOON ANCHOR AP data extraction status

The installed Fate/EXTRA Record demo contains a packaged archive. A read-only
header check with [repak v0.2.3](https://github.com/trumank/repak/releases/tag/v0.2.3)
reported that the archive is encrypted and no key was provided. The archive
could not be listed, so no card data was extracted.

The Windows x64 ZIP matched the published SHA256
`6720d602144d75df477a99d5bedb6ea780997546afc335901d4937cafeaa73fa`.
The tool is stored under the local Git exclusion `.local/`.

Next, obtain an authorized key or supported export from the publisher before
attempting to read packaged card tables. No key recovery, game modification,
or bulk extraction was performed. The public showcase sample in
`saber-level-1.txt` remains separate from the installed demo's data.
