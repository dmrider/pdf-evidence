# Third-Party Notices

What a default install (`pip install pdf-evidence`, no extras) brings in, and under which
licences. Rerun `scripts/license_check.py` in a default install before each release; it fails on
GPL or AGPL packages.

## PDF reading: pypdfium2 and PDFium

`pypdfium2` (Apache-2.0 or BSD-3-Clause) ships a compiled PDFium (BSD-3-Clause), which bundles
other libraries. Their licence texts are in the installed wheel, under
`pypdfium2-<version>.dist-info/licenses/`. An installer that copies the Python environment must
keep that folder.

The libraries bundled on desktop builds include abseil (Apache-2.0), Anti-Grain Geometry 2.3
(permissive), dragonbox (Apache-2.0 with LLVM exception, or Boost), fast_float, FreeType (FreeType
License), HarfBuzz (MIT), Highway (Apache-2.0), ICU (Unicode License), Little CMS (MIT),
libjpeg-turbo (IJG and BSD-3-Clause), OpenJPEG (BSD-2-Clause), libpng (libpng License), libtiff
(libtiff License), simdutf, zlib (zlib License) and LLVM libc (Apache-2.0 with LLVM exception).

Three of those licence files mention the GPL, and none puts GPL code in the library:

- LLVM libc and dragonbox: the LLVM exception, which only allows combining with GPLv2 software.
- ICU: one section covers `aclocal.m4`, a build-time autoconf macro under the GPL with the
  autoconf exception. It is not part of the compiled library.

## Other runtime packages

| Package | Licence |
|---|---|
| pillow | MIT-CMU |
| pytesseract | Apache-2.0 |
| packaging (pulled in by pytesseract) | Apache-2.0 or BSD-2-Clause |
| PyYAML | MIT |

## Installed separately

- **Tesseract OCR** (Apache-2.0), a separate program that OCR calls. Its Windows and macOS
  builds carry their own notices.

## Development only

- **`dev` extra**: pytest (MIT), reportlab (BSD), pypdf (BSD-3-Clause) and cryptography
  (Apache-2.0 or BSD-3-Clause), for the tests and the made-up test PDFs.
