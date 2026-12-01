/// Read-only USB VID/PID boot-mode & recovery triage for ASTRO 25 radios.

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UsbMode {
    PortableNormal,
    MobileNormal,
    FlashZapBootloader,
    TiOmapIplRecovery,
    Unknown,
}

#[derive(Debug, Clone)]
pub struct UsbTriageReport {
    pub vid: String,
    pub pid: String,
    pub mode: UsbMode,
    pub summary: String,
    pub next_step: String,
}

pub fn triage_usb_ids(vid: &str, pid: &str) -> UsbTriageReport {
    let v = vid.trim().trim_start_matches("0x").trim_start_matches("0X").to_ascii_lowercase();
    let p = pid.trim().trim_start_matches("0x").trim_start_matches("0X").to_ascii_lowercase();

    match (v.as_str(), p.as_str()) {
        ("0cad", "1001") | ("0cad", "1002") => UsbTriageReport {
            vid: v,
            pid: p,
            mode: UsbMode::PortableNormal,
            summary: "ASTRO 25 Portable Normal Mode (XTS 1500/2500/MT1500/PRC-153 CDC-ACM)".to_string(),
            next_step: "Safe for normal read/write over USB-PPP (Partition 0x80). Run `open_astro_cli ports`.".to_string(),
        },
        ("0cad", "1003") | ("0cad", "1010") | ("0cad", "1011") | ("0cad", "1014") | ("0cad", "1015") => UsbTriageReport {
            vid: v,
            pid: p,
            mode: UsbMode::MobileNormal,
            summary: "ASTRO 25 Mobile Normal Mode (XTL 1500/2500/5000 / PM 1500)".to_string(),
            next_step: "Use Mobile profile (`check-family --radio-model \"XTL 5000\"`) and back up 0x80/0x81/0x82 before writes.".to_string(),
        },
        ("0cad", "1000") | ("0cad", "10f0") => UsbTriageReport {
            vid: v,
            pid: p,
            mode: UsbMode::FlashZapBootloader,
            summary: "FlashZap Bootloader Mode (Motorola Flash Bootloader active)".to_string(),
            next_step: "Do NOT power-cycle mid-flash. Ensure udev rules (99-openastro.rules) are installed and inspect firmware state before any recovery.".to_string(),
        },
        ("0451", "3f00") | ("0451", "3f02") => UsbTriageReport {
            vid: v,
            pid: p,
            mode: UsbMode::TiOmapIplRecovery,
            summary: "TI OMAP IPL Recovery Mode (Low-level OMAP Boot ROM)".to_string(),
            next_step: "Radio failed to reach FlashZap/OS. Keep stable bench power; needs OMAP IPL -> FlashZap bootstrap before RCMP.".to_string(),
        },
        _ => UsbTriageReport {
            vid: v,
            pid: p,
            mode: UsbMode::Unknown,
            summary: "Unrecognized USB VID/PID for ASTRO 25".to_string(),
            next_step: "Check cable / USB-UART bridge (FTDI/CP210x) or run `open_astro_cli ports`.".to_string(),
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_triage_usb_modes() {
        assert_eq!(triage_usb_ids("0x0CAD", "0x1001").mode, UsbMode::PortableNormal);
        assert_eq!(triage_usb_ids("0cad", "1011").mode, UsbMode::MobileNormal);
        assert_eq!(triage_usb_ids("0cad", "1000").mode, UsbMode::FlashZapBootloader);
        assert_eq!(triage_usb_ids("0451", "3f00").mode, UsbMode::TiOmapIplRecovery);
        assert_eq!(triage_usb_ids("1234", "5678").mode, UsbMode::Unknown);
    }
}
