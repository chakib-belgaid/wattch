# Development task runner. Install: https://github.com/casey/just

default:
    just --list

build:
    cargo build --workspace

test: test-rust test-python test-ext

test-rust:
    cargo test --workspace

# Assumes a venv already exists at clients/python/.venv (see README quick start).
test-python:
    cargo build -p wattch-testd
    clients/python/.venv/bin/python -m pytest clients/python/tests

test-ext:
    cd editors/vscode-energy-tests && npm test

lint:
    cargo clippy --workspace --all-targets -- -D warnings
    cargo fmt --all --check

fmt:
    cargo fmt --all

# Documentation site (Docusaurus, Node 20+). Live preview at http://localhost:3000/wattch/
docs:
    cd website && npm ci && npm start

docs-build:
    cd website && npm ci && npm run typecheck && npm run build
