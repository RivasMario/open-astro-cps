# Clean-Room Compliance & Interoperability Policy

OpenAstro CPS is an independent, clean-room open-source implementation for programming and backing up personally owned Motorola ASTRO 25 radios.

## 1. What Is Allowed vs. Prohibited in This Repository

| Category | Status | Rationale |
|---|---|---|
| Proprietary Motorola binaries (`.dll`, `.exe`, `.sys`, `.cab`, `.msi`, `.iso`) | **Prohibited** (`0` tracked) | Never redistribute copyrighted vendor binaries. |
| Raw decompiled C/assembly dumps (`*_decomp.txt`, raw Ghidra output) | **Prohibited** (removed from repo) | Keep only clean-room protocol & data-format specifications, never raw decompiler output. |
| Motorola System Keys / ASK / UCM key-cracking tools | **Prohibited** | OpenAstro only configures user-supplied keys on user-owned radios; never circumvents third-party encryption. |
| Clean-room wire specs, ISH block maps, and original Python/Rust code | **Allowed** (MIT License) | Functional interoperability specifications (opcodes, CRC-16-CCITT, byte offsets, JSON schemas) implemented from scratch. |
| User's own radio codeplug backups (`backups/*.cpg`, `*.tun`) | **User Fixtures** | Generated from the maintainer's personally owned surplus radios for regression testing. |

## 2. White-Room Implementation Audit (2026-11-30)
- **Tracked Binaries Check (`git ls-files`):** `0` vendor `.dll`, `.exe`, `.sys`, `.cab`, `.msi`, `.zip`, or `.iso` files in git.
- **Source Code Check (`src/`, `rust/`):** `0` copied vendor strings, `0` linked proprietary DLLs, `0` raw Ghidra code. All protocol framing, CRC-16-CCITT, PPP/IPCP/TCP, ISH layout encoding, and the dark-mode Web UI are original Python and Rust code.
- **Documentation Cleanup:** Removed `docs/re/nextgen10_rcmp_methods_decomp.txt` and `docs/re/nextgen10_unlocksecurity_decomp.txt` from git tracking and scrubbed implementation docstrings in `src/open_astro/protocol/unlock.py` and `unlock_session.py` to reference only the wire specification.
- **Hardware Safety Locks:** Partition `0x82` (RF tuning/soft-pots) is strictly read-only; Partition `0x81` (serial/FLASHcode) is locked by default (`--unlock-81` required); Portable/Mobile cross-flashing is blocked by default.

> *Note: This document describes engineering clean-room hygiene for open-source interoperability (e.g., 17 U.S.C. § 1201(f) / clean-room specification separation), not formal legal counsel.*
