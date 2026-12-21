# Scripts

Run from **repo root**.

## Build wheel (with latest console)

```bash
bash scripts/wheel_build.sh
```

- Builds the console frontend (`console/`), copies `console/dist` to `src/qwenpaw/console/dist`, then builds the wheel. Output: `dist/*.whl`.

## Build website

```bash
bash scripts/website_build.sh
```

- Installs dependencies (pnpm or npm) and runs the Next.js static export. Output: `website/out/`.

## Build Docker image

```bash
bash scripts/docker_build.sh [IMAGE_TAG] [EXTRA_ARGS...]
```

- Default tag: `qwenpaw:latest`. Uses `deploy/Dockerfile` (multi-stage: builds console then Python app).
- Example: `bash scripts/docker_build.sh myreg/qwenpaw:v1 --no-cache`.

### Build the offline-ready image (Office/PDF toolchain)

The default image does not preinstall the Office/PDF toolchain; the `docx`,
`pptx`, `xlsx`, and `pdf` skills install what they need at task time. For
offline or air-gapped deployments, build the variant that bakes in
LibreOffice, pandoc, poppler, qpdf, tesseract, ffmpeg/ffprobe, and the
matching Python/npm libraries:

```bash
DOCKERFILE=deploy/Dockerfile.offline bash scripts/docker_build.sh qwenpaw:offline
```

Chinese official-document fonts (仿宋_GB2312 / 方正小标宋简体 / 楷体_GB2312) plus
the Windows-style 黑体/SimHei, 宋体/SimSun (+新宋体/NSimSun, SimSun-ExtB), Arial
and Times New Roman faces are baked in too and registered with fontconfig
(`fc-cache` / `fc-match`); see `deploy/fonts/README.md` for the sources,
licensing notes and `deploy/fonts/download.sh`. The build fails when a shipped
family (or an Arial / Times New Roman bold/italic weight) does not resolve to
the real font file.
`ffmpeg` / `ffprobe` are preinstalled for transcoding, metadata probing and
thumbnail extraction.

For a **v2.3.0-baseline** offline image, use the v2.3.0 checkout's own
`deploy/Dockerfile.offline` (its shared layers track v2.3.0's
`deploy/Dockerfile`) together with `deploy/build-anonymous.sh`. It carries the
same font/Office additions, and **no custom plugin is baked in** — plugins are
installed at runtime through the plugin manager:

```bash
cd <v2.3.0-checkout>
ALIAS_TAG=qwenpaw:2.3.0 bash deploy/build-anonymous.sh
```

- The variant is much larger than the default image (~2 GB extra for the
  system packages).
- `deploy/Dockerfile` is left untouched; `deploy/Dockerfile.offline` is a copy
  that adds the toolchain and fonts, so keep the shared parts in sync when
  either file changes.

## Run Test

```bash
# Run all tests
python scripts/run_tests.py

# Run all unit tests
python scripts/run_tests.py -u

# Run unit tests for a specific module
python scripts/run_tests.py -u providers

# Run integration tests
python scripts/run_tests.py -i

# Run all tests and generate a coverage report
python scripts/run_tests.py -a -c

# Run tests in parallel (requires pytest-xdist)
python scripts/run_tests.py -p

# Show help
python scripts/run_tests.py -h
```