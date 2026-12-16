# Development task runner. Install: https://github.com/casey/just

default:
    just --list

build:
    cargo build --workspace

test: test-rust test-python test-java test-js test-go test-ext

test-rust:
    cargo test --workspace

# Assumes a venv already exists at clients/python/.venv (see README quick start).
test-python:
    cargo build -p wattch-testd
    clients/python/.venv/bin/python -m pytest clients/python/tests

# Assumes the plugins are installed in the same venv (see plugins/python/README.md).
test-plugins:
    clients/python/.venv/bin/python -m pytest plugins/python/wattch-carbon-ember/tests plugins/python/wattch-carbon-electricitymaps/tests

test-java:
    cargo build -p wattch-testd
    cd clients/java && mvn -q verify

test-js:
    cargo build -p wattch-testd
    cd clients/javascript && npm ci && npm test

test-go:
    cargo build -p wattch-testd
    cd clients/go && test -z "$(gofmt -l .)" && go vet ./... && go test -race ./...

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

# System packages (.deb, .rpm, .apk) in target/packages. Needs nFPM and
# `rustup target add x86_64-unknown-linux-musl` (adjust for arm64).
packages:
    cargo build --release -p wattch-powerd -p wattch-cli -p wattch-testd -p wattch-mcp
    cargo build --release --target x86_64-unknown-linux-musl -p wattch-powerd -p wattch-cli -p wattch-testd -p wattch-mcp
    packaging/build-packages.sh target/release target/x86_64-unknown-linux-musl/release

# Installs each package in a container of its distribution. Needs Docker.
test-packages:
    packaging/test-packages.sh
