# OvGME archive compatibility contract

## Basis and evidence

Verified against the legacy OvGME user manual, sections **Mod structure**, **Mod Versioning** and **Making Mod Archives**: [manual, pp. 6–10 (PDF)](https://forum.dcs.world/applications/core/interface/file/attachment.php?id=87665). The [OvGME 1.7.4 source mirror](https://github.com/jweisner/ovgme) independently identifies archive creation, descriptions and versioning as supported features. This is a documentation-derived contract, not yet a test result on an actual installed OvGME client. Do not copy upstream GPL source into this MIT project.

## Export rules

1. Standard classic ZIP container. Use stored/deflate compression; reject ZIP64. The legacy [OvGME 1.7.4 source mirror](https://github.com/jweisner/ovgme) includes [miniz without ZIP64 support](https://github.com/jweisner/ovgme/blob/master/include/thirdparty/miniz/miniz.h). Real-client large archive interoperability still requires verification.
2. The filename stem and sole installable root folder must match exactly. Derive both from the same canonical package name; do not add a version suffix to the download filename alone. Do not put an extra wrapper folder around the payload.
3. The payload mirrors the selected destination root, relative to that root. The exporter must not prepend any absolute/configured base path, drive letter, application or local user directory. Preset labels, optional custom destination names and base-directory references stay in project data, never the archive.
4. `VERSION.txt` is optional at archive root. Prefer an ASCII numeric version with dot-separated components for legacy repository comparisons, but retain printable ASCII version labels from existing mods (e.g. `v1.2-beta`, `1.1.1-DCS-2.9.34-Hotfix`, additional numeric components, and multiline notes). Normalize line endings to LF, trim outer spaces/tabs/newlines, and omit blank versions. Preserve the remaining label, including leading zeroes. Textual version display and comparison semantics in a real OvGME client remain unverified. The legacy [archive version reader](https://github.com/jweisner/ovgme/blob/master/src/gme_tools.cpp#L902) reads the full text for display, while the [repository version comparator](https://github.com/jweisner/ovgme/blob/master/src/gme_repo.cpp#L38) uses only the first three numeric components and treats missing components as zero. Changes to only the fourth component may therefore not trigger repository update detection.
5. `README.txt` is optional at archive root, outside the payload. The manual also identifies description.txt and mod-name text files as description candidates. Prefer one conventional README on export. Author is a project field, not a verified native archive field; optionally include it as human-readable text in README. Do not invent a proprietary manifest or assume UTF-8/non-ASCII descriptions are handled correctly by legacy versions; verify encoding with client fixtures. ASCII is the initial safe export subset, with actionable validation for unsupported characters until tested.
6. Optional root metadata is not copied into the destination application. A file under the named payload folder is installable even if named README.txt. Never silently discard a payload file because its basename looks like metadata.

## Examples (synthetic paths)

Saved Games profile; OVGME destination configured to the user's chosen DCS Saved Games root:

```text
Example Aircraft.zip
├── README.txt
├── VERSION.txt
└── Example Aircraft/
    └── Mods/aircraft/ExampleAircraft/entry.lua
```

Installation profile; OVGME destination configured to the actual DCS installation root:

```text
Example Cockpit.zip
├── VERSION.txt
└── Example Cockpit/
    └── Mods/aircraft/ExampleAircraft/Cockpit/Scripts/example.lua
```

Generic/custom application profile; OvGME destination configured to the installation root of a fictional application:

```text
Example Theme.zip
├── VERSION.txt
└── Example Theme/
    └── config/themes/blue.ini
```

The same format works for any target, including the Microsoft Flight Simulator Community preset.
These are structurally valid synthetic templates, not functional mods. The configured root is set
in OvGME, not encoded in an invented target field. Use separate projects/configurations for
different destination roots; never combine or automatically prepend a base directory.

## Import and validation contract

Require exactly one top-level installable container, recognizing implicit ZIP directories too. If its name differs from the uploaded ZIP stem (for example, a timestamped download), use the internal folder as the project name and notify the user. Re-export with the matching canonical filename and folder. No extra root folders or arbitrary top-level files are accepted. Separate recognized root metadata from payload. Validate path components, duplicates (including case-insensitive Windows collisions), file/directory conflicts, entry types, encryption, compression, size, count, and integrity before promoting the staged import. Fail for malformed or ambiguous containers or unsafe extras; an explicit future repair workflow may propose safe changes. Preserve recognized metadata with documented version-label normalization; expose unsupported encodings or control characters to the user. Do not extract using unvalidated paths. Reject absolute, drive/UNC, traversal, control/NUL, Windows device names, trailing dot/space and alternate data stream names. Use safe relative ZIP paths with forward slashes and controlled filenames.

## Phase 1 client verification matrix (not completed)

- Export canonical fixtures for all presets and import them into OvGME 1.7.4 in a disposable test directory; confirm name/version/description visibility, enable/disable and accurate relative paths. Never test against a live application installation.
- Compare archives generated by OvGME's Make Mod-Archive feature with our fixtures; test names with spaces, versions 1/1.2/1.2.3/1.0.0.0, absent metadata, UTF-8, classic ZIP archives above 2 GiB, and ZIP64 rejection.
- Round-trip valid files; ensure root metadata is not installed, payload bytes match, and original destination is restored by OvGME.
- Check other installed/shared client versions as available. Record verified client version and results. Do not claim universal compatibility until supported.

## Phase 1 implemented engine behavior

- Preview and export share the canonical metadata/path/manifest policies. The ZIP is built in a
  temporary sibling directory, checked against the manifest and streamed back for CRC validation
  before publication. No source files or user destination directories are modified.
- Imports validate a classic ZIP end record and bounded central-directory records before allocating
  ZIP entries. All members must be standard stored or deflated regular files or directories;
  encryption, ZIP64, extra roots, ambiguous metadata, unsafe paths, and link/reparse-point entries
  are rejected. Original filenames are checked before Windows normalization. Root metadata is read
  separately; payload is extracted to a private staged directory and promoted only on success.
- The imported README text is preserved as description; author annotations remain human-readable,
  not parsed as a supposed native field. Version text supports ASCII labels, including ASCII
  text saved with UTF-8 or UTF-16 BOMs, and is normalized to ASCII on export. Non-ASCII or unsafe
  control characters still fail validation. Case-insensitive README/description/mod-folder/ZIP-stem
  aliases are recognized, but ambiguity is rejected. Payload names are preserved exactly and checked for conservative Windows
  case/Unicode collisions.
- The default engine uses stored compression; deflate is opt-in and subject to the same ratio
  limit as imports. Default ceilings: 4,000,000,000 archive bytes (about 3.73 GiB);
  3,900,000,000 total expanded bytes and per-file bytes (about 3.63 GiB), leaving space
  for ZIP framing and metadata; 50,000 entries (including inferred folders); 1,100:1 per-entry
  expansion (allows highly repetitive valid DEFLATE payloads while enforcing the same
  independent expanded-byte bounds); 1 MiB metadata; 16 MiB central directory. Configurable positive limits are
  bounded by the application classic ZIP ceiling. The streaming writer explicitly selects
  ZIP32 methods from [stream-zip](https://stream-zip.docs.trade.gov.uk/api/methods/) so
  offsets above Python zipfile's conservative 2 GiB threshold do not trigger ZIP64.
  Stored files are checksummed in a bounded first pass and streamed with CRC verification
  in a second pass; final archives are still checked by the independent strict reader.
  These are application decisions, not verified OvGME client size limits. Packages requiring
  ZIP64 remain unsupported.
- Source and destination paths must be under application-controlled, exclusively owned storage.
  The engine rejects symlinks/reparse points and hardlinked input files, and no overwrite is
  permitted. Phase 2 must enforce safe storage ownership and concurrency; the engine is not
  a hosted filesystem sandbox.

The supplied [client smoke instructions](client-smoke.md) generate small synthetic archives for
both target profiles, verify target bytes after enabling/disabling, and record actual client
observations. Automated archive compatibility tests are implemented; manual real-client results
are still outstanding.
