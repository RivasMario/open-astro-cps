# Peripheral & Supporting DLL Inventory — ASTRO 25 CPS Suite

Complete inventory of the **83 unique PE binaries** (`.exe`, `.dll`, `.ocx`, `46.11 MB` total) in the extracted Motorola ASTRO 25 CPS / Depot tree (`depot_tree`), plus key findings from checking the peripheral DLLs on **2026-12-17**.

> **Scope note:** Security, licensing, and hardware-token binaries are listed at PE version-metadata level only (no entitlement/access-control internals extracted).

---

## Key Finding: `Strm_0` 2-Byte Checksum (`fhAdk10c.dll`)

Checking `fhAdk10c.dll` (`88 KB`, ADK File Handler) revealed `CFhAdkIshArchHandler::CalcDirStrmChecksum` at **`0x10008220`**, which computes the previously unverified 2-byte big-endian trailer at the end of `DataStg/Strm_0`:

```python
checksum = (sum(records_bytes) - 0x5555) & 0xFFFF  # stored big-endian
```

Verified **4 / 4** against every fleet backup:
- `205CFR2930.cpg` → `0x05af` (exact)
- `205CMB2249_ADP.cpg` → `0x115d` (exact)
- `407CHT0214.cpg` → `0xa364` (exact)
- `721CLZ0655.cpg` → `0xa213` (exact)

Wired into `open_astro.parsers.cpg_parser.strm0_checksum()` and `CpgWriter._recompute_strm0_checksum()` so every modified, added, or removed `.cpg` block keeps `Strm_0` valid.

Also corrected in our earlier assumptions:
- **`pip50c.dll` (`208 KB`)** is **NOT** printing/preferences — it is *"Release Object Instance programming DLL"*, CMU Amulet's core `Am_Object` / `Am_Constraint` / `Am_Formula` runtime (`1,147` exports).
- **`ruiX50c.dll` / `udcXAdk10c.dll` / `udcDrXAdk10c.dll`** are **NOT** XML import/export — they are the File Open/Save & COM port picker dialogs (`CUiFileDlg`, `CUiPortDlg`, `CudcXAdkFileDlg`) plus `udcDrXAdkGetUUIDFromDevice`.
- **`PBT2.dll` (`244 KB`)** is `MultiIntPbt4.Pbt4` (`IPbt4`, `IPbt4Int2`) — Motorola's `.pbt` factory/Depot build-tool format, paired with `CFhAdkPbtHandler` in `fhAdk10c.dll`.

---

## Complete Categorized Inventory (Motorola vs. Third-Party)

### 1. Core Application Host & RDK Engine (5 primary + 3 runtime/file)
| File | Size | Exports / ProgID | Role |
|---|---:|---|---|
| `PatPort.exe` / `PatPortDepot.exe` | 24.9 MB | — | Main MSVC6 registration host (~85,297 fns; `92.5%` of calls hit top 5 RDK DLLs) |
| `Rud50c.dll` | 656 KB | C++ | UI-database controllers, tree, `Am_Formula` constraints |
| `Rui50c.dll` | 536 KB | C++ | Amulet/MFC UI pages, dialogs, tables, controls |
| `udcIsh10c.dll` | 240 KB | C++ | Codeplug ↔ UI-database exchange & scaling transforms |
| `pip50c.dll` | 208 KB | 1,147 | CMU Amulet core `Am_Object` / `Am_Constraint` / `Am_Formula` runtime |
| `cgIsh10c.dll` | 200 KB | C++ | ISH block/field/ILS/union schema, CRC-16, partition access rights |
| `Rdb50c.dll` | 176 KB | C++ | In-memory DB records, ranges, dropdown lists, references |
| `fhAdk10c.dll` | 88 KB | 223 | `.cpg` CFBF handler, 40-bit RC4, `CalcDirStrmChecksum`, `.s19`/`.pbt` handlers |
| `UdcDrIsh10c.dll` | 84 KB | C++ | Document ↔ device COM bridge (`WriteToDevice` → `IVirtualRadio`) |
| `adkGen10c.dll` | 24 KB | 10 | `CAdkGenException` helper |

### 2. Radio Session, Serial/USB & Remote Protocols
| File | Size | Exports / ProgID | Role |
|---|---:|---|---|
| `NextGen10.dll` | 240 KB | COM | `CVirtualRadio`, `CRcmpBundler`, `CRcmpProtocol` (RCMP session engine) |
| `ByteData10.dll` | 128 KB | `ByteData.RawBytes` (`IRawBytes`) | Byte stream / USNET / USB adapter layer |
| `RadioCustStack10.dll` | 120 KB | C++ | US Software USNET embedded async-HDLC PPP/TCP stack |
| `RemoteProtocols01.dll` | 80 KB | `RemSBEP`, `RemESBEP`, `RemSB9600` | COM server for legacy SB9600 / SBEP / ESBEP protocols |
| `mcomUnknown.dll` | 68 KB | COM | "Motorola Unknown VirtualRadio" fallback COM stub |
| `iDEN_PST.DLL` | 64 KB | C++ | Legacy iDEN PST_CORE driver DLL |
| `ConnWinSock10.dll` | 64 KB | 8 (`OpenPPP`, `OpenSock`, ...) | WinSock & PPP dial-up helper wrapper |
| `PortManager10.dll` | 60 KB | 9 (`CPortManager`) | Win32 SetupAPI COM/USB port & radio enumeration |
| `PatComm10.dll` | 48 KB | `PatComm10.PatCommProto10` (`IRawBytes`) | COM wrapper over `PortManager10` |
| `RadioSerial10.dll` | 48 KB | 18 (`CCommPort`) | Win32 serial port DCB / timeout / baud helper |
| `fudally_usb.dll` | 48 KB | 31 (`FudallyUSBDevice`) | Motorola USB device wrapper (SetupAPI) |
| `NetVRClientLib.dll` / `INetVR.dll` | 32 / 16 KB | .NET / COM | Remote/network `VirtualRadio` client (OTAP / POP25) |
| `NetworkProgrammerDllRegister.exe` | 11.5 KB | — | Registration helper for network programmer COM DLLs |

### 3. UI Dialogs, Printing, Build Format, OTAP & Utilities
| File | Size | Exports / ProgID | Role |
|---|---:|---|---|
| `PBT2.dll` | 244 KB | `MultiIntPbt4.Pbt4` (`IPbt4`, `IPbt4Int2`) | Motorola `.pbt` build-tool format COM server |
| `Prn50c.dll` | 188 KB | 219 (`CPrListPrintJob`, `CPrLogical*`) | Printing, report generation & Jet OLEDB 4.0 export |
| `RSS_Launcher.exe` | 124 KB | — | ADK application launcher |
| `Macro.dll` | 64 KB | `Macro.ADKMacro` | ADK macro automation (`macroadk.tmp`) |
| `ruiX50c.dll` | 44 KB | 68 (`CUiFileDlg`, `CUiPortDlg`) | File Open/Save & COM port picker dialogs |
| `udcXAdk10c.dll` | 32 KB | 20 (`CudcXAdkFileDlg`) | ADK-extended file dialog (quick info, registry dirs) |
| `udcDrXAdk10c.dll` | 28 KB | 9 (`udcDrXAdkGetUUIDFromDevice`, ...) | Device UUID read & temp-file helper |
| `ReportViewer.exe` | 32 KB | — | Standalone report viewer |
| `PNWatcherApp.dll` | 28 KB | — | Process/plug-and-play watcher |
| `OtapRWCDTimer.dll` / `Exe` | 24 / 24 KB | 11 | Shared-memory OTAP read/write lock & countdown timer |
| `remove_p2k_devices.exe` / `remove_fudally_devices.exe` | 36 / 36 KB | — | USB driver cleanup utilities |

### 4. Security, Entitlement & Hardware-Token Modules (Metadata Only)
`EncatenComponent.dll` (136 KB), `iBtnWrapperDLL.dll` (100 KB), `iBtnEncDec.dll` (76 KB), `authAES.dll` (60.5 KB), `Security.exe` (52 KB, *Feature Access Setup Application*), `SECURITYLIB.dll` (44 KB), `SSLManagerComp.dll` (42 KB), `LicenseGenerator.exe` (28 KB), `EncryptionSink.dll` (20 KB). *(Not analyzed for access-control/entitlement internals.)*

### 5. Stock Third-Party, Maxim 1-Wire & OS Scaffolding
- **Dallas Semiconductor / Maxim 1-Wire drivers:** `IBFS32.dll` (128 KB), `IBUSB32.dll` (130 KB), `ib90usb.dll` (92 KB), `Ib10e32.dll` (84 KB) — standard `TM*` DS9490/DS1410E drivers.
- **OpenSSL / .NET wrappers:** `libeay32.dll` (1.1 MB), `ssleay32.dll` (240 KB), `ManagedOpenSsl.dll` (135 KB), `DataStoreDecryptionHandler.dll` (12.5 KB, *Blue Tree Labs OpenSSL.NET*), `Interop.NEXTGENLib.dll` (21 KB).
- **Help / UI controls / Testing:** `Roboex32.dll` (1.06 MB), `KeyHelp.ocx` (340 KB), `Keyhh.exe` (24 KB), `RHGBTN32.DLL` (60 KB), `inetwh32.dll` (48 KB), `pvdt60.ocx` (730 KB, ProtoView), `VTest6.ocx` (60 KB, Rational Visual Test).
- **Windows / VC6 / InstallShield:** `WdfCoInstaller*`, `wudfupdate*`, `winusbcoinstaller`, `DPInst`, `difxapi`, `mfc42`, `msvcp60`, `msvcrt`, `Msvcirt`, `atl`, `OLEAUT32`, `olepro32`, `dbghelp`, `ISBEW64`, `isrt`, `_isres_0x0409`, `_isuser_0x0409`, `Intro.exe`, `TSCC.exe`, `dotnetinstaller.exe`.
