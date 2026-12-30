# Security scans

Glance opens images and PDFs, often from untrusted sources. Nearly all of the code that parses those files is in
libraries the Flatpak bundles: **Pillow** (with its own copies of libjpeg, libpng, libtiff, libwebp and others),
**Poppler** and **pypdf** (PDF support, on `main` for 1.1). Everything else comes from the GNOME runtime, which Flathub
maintains and updates separately. So the scans below focus on the bundled libraries, and they run before each release.

## Automatic checks

Since 2026-12-01 the **Security** workflow (`.github/workflows/security.yml`) runs pip-audit on the PyPI packages the
manifest bundles, bandit on `src/` (failing on medium or high), gitleaks over the full history, and the Flathub manifest
lint: on every push to `main`, on pull requests, and every Monday, so a new advisory for a bundled library shows up
even when nothing here changed. GitHub's secret scanning (with push protection), Dependabot alerts and CodeQL are on too.
Dependabot doesn't read Flatpak manifests, so the bundled libraries are covered by the workflow's pip-audit job; Dependabot
keeps the workflow's actions current. The full grype scan of the built Flatpak (it needs a build) still runs before each
release, by hand, as below.

## How to run them

Everything runs in throwaway containers; nothing is installed on the host. `APP` is an installed copy of the Flatpak.

```
APP=~/.local/share/flatpak/app/io.github.kaibae19.Glance/current/active/files

# Bundled Python libraries against the PyPI advisory database
docker run --rm python:3.14-slim sh -c 'pip install -q pip-audit;
  printf "pillow==13.0.0\npypdf==7.4.2\n" > r.txt; pip-audit -r r.txt --no-deps --disable-pip'

# The installed Flatpak, including the C libraries inside the Pillow wheel
docker run --rm -v $APP:/app:ro anchore/grype:latest dir:/app

# Glance's own code
docker run --rm -v $PWD:/src:ro python:3.14-slim sh -c 'pip install -q bandit; bandit -r /src/src'

# Secrets anywhere in the git history
docker run --rm -v $PWD:/repo:ro zricethezav/gitleaks:latest git /repo --redact

# Flathub's manifest checks
flatpak run --command=flatpak-builder-lint org.flatpak.Builder manifest io.github.kaibae19.Glance.json
```

## Results

### 2026-10-30: 1.0.1 → 1.0.2

Tools: pip-audit 2.10.1, grype 0.121.0, bandit 1.9.4, gitleaks 8.30.1, flatpak-builder-lint from org.flatpak.Builder
(flatpak-builder 1.4.9).

| Check | 1.0.1 | 1.0.2 / `main` |
|---|---|---|
| Pillow (grype) | 12.1.1: **59 advisories** (5 critical, 35 high, 19 medium), all fixed in 13.0.0 | 13.0.0: **0** |
| pypdf (pip-audit), `main` only | 6.9.2: **62 advisories**, all fixed in 6.21.2 | 6.21.4: none known |
| Poppler, `main` only | 26.10.0 | 26.10.0, the current upstream release. Not matched against an advisory database: the ones checked track distribution packages, not upstream releases. |
| Glance's code (bandit) | 2 low: `assert` statements, not security-relevant | same |
| Secrets in history (gitleaks) | none in 52 commits | none |
| Manifest lint | passes | passes |

**1.0.2** (from `release-1.0`) updates the bundled Pillow to 13.0.0 and changes nothing else. `main` has the same
update plus pypdf 6.21.4. Both were tested against the new versions: the unit tests, the UI smoke test (open, edit,
markup, export, settings, and on `main` PDF open, undo and save), and ten sample images (PNG, JPEG, WebP, TIFF, GIF,
BMP) decoded inside the built Flatpak.

If you installed 1.0.0 or 1.0.1, update to 1.0.2: `flatpak update`, or install the new release bundle.

### 2026-12-01: routine sweep (1.0.2 installed, `main` at 233e1cf)

Tools: pip-audit 2.10.1, grype 0.121.0, bandit 1.9.4, gitleaks (latest image), flatpak-builder-lint from org.flatpak.Builder.

| Check | Result |
|---|---|
| Pillow 13.0.0 + pypdf 6.21.4 (pip-audit) | no known vulnerabilities |
| Installed 1.0.2 Flatpak (grype) | no vulnerabilities found |
| Glance's code (bandit) | 2 low (the same `assert` statements) |
| Secrets in history (gitleaks) | none in 55 commits |
| Manifest lint | passes |

### 2026-12-30: pypdf 6.21.4 → 7.4.2, one Pillow exception

The weekly run on 2026-12-28 failed on two new advisories. Neither affects 1.0.2 in use: it has no PDF support, and
Glance doesn't use the part of Pillow concerned.

| Advisory | What it is | What we did |
|---|---|---|
| CVE-2026-150312, pypdf before 7.2.0 (`main` only) | a crafted PDF can exhaust memory | updated to 7.4.2, which also has the later memory limits |
| CVE-2026-137940, Pillow up to 13.0.0 | a crash when ImageMath divides by -1 | no fixed release yet. Glance never uses ImageMath, so the workflow skips this one advisory, and fails if `src/` starts using ImageMath. The exception goes when a fixed Pillow is out. |

Tested with exactly these versions (Pillow 13.0.0, pypdf 7.4.2): the unit tests, the UI smoke test including PDF open,
rotate, reorder, insert, delete, undo and save, and 25 PDFs from a Linux system opened, rotated, reordered and saved.
