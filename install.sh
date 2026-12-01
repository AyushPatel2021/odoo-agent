#!/usr/bin/env bash
# One-command install of odoo-agent (tools on PATH, skill links, native tools). ./install.sh --help
cd "$(dirname "$(readlink -f "$0")")" && exec python3 -c 'import sys; from odoo_agent.install import main; sys.exit(main(sys.argv[1:]))' "$@"
