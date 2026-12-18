# MOON ANCHOR scope and milestone

The first milestone is a local, data-only manifest validator with one original example and automated tests. The format accepts version `1.0.0` and JSON content files under the manifest directory. Each content file contains a title and description. No scripts, binaries, runtime loading or installation are supported.

The second milestone adds a standalone Python importer. It validates the manifest and returns content records in memory. Its command line interface prints JSON to standard output. It does not install content, write game files, or execute mod code.

The third milestone adds a local terminal preview of validated content. It displays the mod information and ordered records, escaping control characters and non-ASCII text for terminal display. The preview reads the self-owned sample and writes its display to standard output.

An Unreal sample project and its content loader are future work. No Unreal build has been tested. Fate/EXTRA Record compatibility remains unverified. Integration requires a supported route or written permission and safe, authorized validation.
