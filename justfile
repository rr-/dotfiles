# Install configuration modules, and run the regression tests.

# install one or more modules of cfg/, as ./install does
install +modules:
    #!/usr/bin/env bash
    set -euo pipefail
    for module in {{ modules }}; do
        ./install "$module"
    done

# run the regression tests: the installer's, diffview's and the Rust tools'
test:
    uv run --extra dev python -m unittest discover -s tests
    uv run --no-project --with pygments==2.21.0 --with-editable opt/diffview \
        python -m unittest opt/diffview/test_review.py
    cargo test --locked --manifest-path opt/trash/Cargo.toml
    cargo test --locked --manifest-path opt/cull/Cargo.toml

# the modules install takes, one a line: j's completion reads these
[private]
_complete-install:
    @for d in cfg/*/__main__.py; do d=${d#cfg/}; echo "${d%/__main__.py}"; done
