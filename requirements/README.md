# Bundled engine dependencies

`app-lock.txt` is for the app's standalone CPython 3.13 on macOS 14 or later,
arm64. It contains the complete runtime dependency set and a SHA-256 for each
wheel. The app does not currently bundle an x86_64 Python. The build rejects
source distributions and runs both the project/lock check and `pip check`.
The local project is installed with `--no-deps`; build-backend dependencies are
not part of this runtime lock.

The project declares `turingscreencli` from a specific Git commit. Its PyPI
0.1.0 wheel is used for hash-verified installation: its Python files were
compared byte-for-byte with the files installed from that commit. The source
URL and commit are also checked by `app/scripts/check-engine-deps.py`. When
changing that source or version, repeat the comparison before updating that
check. Review the wheel metadata and licenses as well.

To update, use the exact standalone Python version and platform in
`app/scripts/build.sh`, in a temporary directory and virtual environment:

```sh
python3.13 -m venv /tmp/quota-lock-venv
/tmp/quota-lock-venv/bin/python -m pip download --only-binary=:all: --dest /tmp/quota-lock-wheels 'turingscreencli==0.1.0' 'pyusb>=1.2.1' 'Pillow>=9.0.0'
/tmp/quota-lock-venv/bin/python -m pip hash /tmp/quota-lock-wheels/*.whl
```

Start with an empty wheel directory. Replace the versions and hashes in
`app-lock.txt` with the downloaded wheel versions and hashes, including all
transitive dependencies. Update the download requirements above when the
project requirements change. Check the Git source comparison described above,
install into a fresh temporary environment with `--require-hashes`, install the
project with `--no-deps`, and run `app/scripts/check-engine-deps.py` and
`python -m pip check`. Run the dependency tests and the full test suite before
using the new lock. Only the selected wheel for each package is authorized;
changing Python or architecture requires downloading and recording suitable
wheel hashes as well.
