use crate::button_table;
use crate::scan_link;
use crate::flashcode::{self, RadioFamily};
use eframe::egui;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

#[derive(Clone, Copy, PartialEq, Eq)]
enum Pane {
    Info,
    Zones,
    Personalities,
    Buttons,
    Adp,
    FlashMap,
    Mobile,
    Tools,
}

pub struct OpenAstroApp {
    backups_dir: PathBuf,
    backup_files: Vec<String>,
    selected_idx: usize,
    active_path: Option<PathBuf>,
    codeplug: Option<Value>,
    pane: Pane,
    zone_filter: Option<usize>,
    zones_expanded: bool,
    chan_search: String,
    fc_input: String,
    fc_output: String,
    adp_name: String,
    adp_hex: String,
    nas_name: String,
    nas_rx: String,
    status_msg: String,
    btn_sel: std::collections::HashMap<(String, usize, bool), u8>,
    scan_zone: String,
    scan_chans: String,
}

impl OpenAstroApp {
    pub fn new() -> Self {
        let backups_dir = find_backups_dir().unwrap_or_else(|| PathBuf::from("backups"));
        let backup_files = list_backup_json_files(&backups_dir);
        let default_idx = backup_files
            .iter()
            .position(|f| f.contains("721CLZ0655_codeplug.json"))
            .unwrap_or(0);

        let mut app = Self {
            backups_dir,
            backup_files,
            selected_idx: default_idx,
            active_path: None,
            codeplug: None,
            pane: Pane::Info,
            zone_filter: None,
            zones_expanded: true,
            chan_search: String::new(),
            fc_input: "000008002410".to_string(),
            fc_output: String::new(),
            adp_name: "ADP_TEST_1".to_string(),
            adp_hex: "A1B2C3D4E5".to_string(),
            nas_name: "NAS MONITOR".to_string(),
            nas_rx: "851.8875".to_string(),
            status_msg: "Ready · Partition 0x82 RF Tuning is Read-Only".to_string(),
            btn_sel: std::collections::HashMap::new(),
            scan_zone: "1".to_string(),
            scan_chans: String::new(),
        };
        app.recompute_flashcode();
        if let Some(name) = app.backup_files.get(app.selected_idx).cloned() {
            let path = app.backups_dir.join(name);
            app.load_from_path(&path);
        }
        app
    }

    fn refresh_backups(&mut self) {
        self.backup_files = list_backup_json_files(&self.backups_dir);
        if self.selected_idx >= self.backup_files.len() {
            self.selected_idx = 0;
        }
    }

    fn load_from_path(&mut self, path: &Path) {
        match std::fs::read_to_string(path)
            .map_err(|e| e.to_string())
            .and_then(|s| serde_json::from_str::<Value>(&s).map_err(|e| e.to_string()))
        {
            Ok(doc) => {
                if let Some(fc) = doc.get("flashcode").and_then(|v| v.as_str()) {
                    let clean: String = fc.chars().filter(|c| c.is_ascii_hexdigit()).take(12).collect();
                    if clean.len() == 12 {
                        self.fc_input = clean;
                        self.recompute_flashcode();
                    }
                }
                self.status_msg = format!("Loaded {}", path.display());
                self.active_path = Some(path.to_path_buf());
                self.codeplug = Some(doc);
                self.zone_filter = None;
            }
            Err(e) => {
                self.status_msg = format!("Load error: {}", e);
            }
        }
    }

    fn save_active(&mut self) {
        let Some(doc) = &self.codeplug else {
            self.status_msg = "No codeplug loaded to save.".to_string();
            return;
        };
        let Some(path) = &self.active_path else {
            self.save_as_dialog();
            return;
        };
        match serde_json::to_string_pretty(doc)
            .map_err(|e| e.to_string())
            .and_then(|s| std::fs::write(path, s).map_err(|e| e.to_string()))
        {
            Ok(()) => self.status_msg = format!("Saved {}", path.display()),
            Err(e) => self.status_msg = format!("Save error: {}", e),
        }
    }

    fn save_as_dialog(&mut self) {
        let Some(doc) = &self.codeplug else { return; };
        if let Some(path) = rfd::FileDialog::new()
            .add_filter("Codeplug JSON", &["json"])
            .set_file_name("codeplug.json")
            .save_file()
        {
            match serde_json::to_string_pretty(doc)
                .map_err(|e| e.to_string())
                .and_then(|s| std::fs::write(&path, s).map_err(|e| e.to_string()))
            {
                Ok(()) => {
                    self.active_path = Some(path.clone());
                    self.status_msg = format!("Saved {}", path.display());
                    self.refresh_backups();
                }
                Err(e) => self.status_msg = format!("Save As error: {}", e),
            }
        }
    }

    fn create_new_codeplug(&mut self, is_mobile: bool) {
        let _ = std::fs::create_dir_all(&self.backups_dir);
        let (fname, model, serial, fc, band, ch_name, rx) = if is_mobile {
            (
                "new_xtl5000_mobile.json",
                "Motorola XTL 5000",
                "500XTL0001",
                "500008-000400-0",
                "700/800 MHz (764-870 MHz)",
                "MOBILE CH 1",
                851.5125,
            )
        } else {
            (
                "new_xts5000_portable.json",
                "Motorola XTS 5000 Model III",
                "205XTS0001",
                "000008-002410-2",
                "700/800 MHz (764-870 MHz)",
                "TAC 1 CLEAR",
                851.5125,
            )
        };
        let doc = json!({
            "radio_model": model,
            "serial_number": serial,
            "flashcode": fc,
            "bandsplit": band,
            "zones": [{
                "zone_number": 1,
                "name": "ZONE 1",
                "channels": [{
                    "channel_number": 1,
                    "name": ch_name,
                    "rx_frequency": rx,
                    "tx_frequency": rx,
                    "voice_type": "P25",
                    "rx_nac": "$293",
                    "rx_only": false
                }]
            }],
            "encryption_keys": [],
            "scan_lists": [],
            "talkgroups": []
        });
        let path = self.backups_dir.join(fname);
        if let Ok(s) = serde_json::to_string_pretty(&doc) {
            if std::fs::write(&path, s).is_ok() {
                self.refresh_backups();
                if let Some(pos) = self.backup_files.iter().position(|f| f == fname) {
                    self.selected_idx = pos;
                }
                self.load_from_path(&path);
            }
        }
    }

    fn recompute_flashcode(&mut self) {
        self.fc_output = match flashcode::format_flashcode(&self.fc_input) {
            Ok(fc) => fc,
            Err(e) => format!("Error: {}", e),
        };
    }

    fn detected_family(&self) -> (RadioFamily, String) {
        let model = self
            .codeplug
            .as_ref()
            .and_then(|c| c.get("radio_model").or_else(|| c.get("model")))
            .and_then(|v| v.as_str())
            .unwrap_or("XTS 5000");
        (flashcode::detect_family_from_model(model), model.to_string())
    }
}

impl eframe::App for OpenAstroApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        ctx.set_visuals(egui::Visuals::dark());

        egui::TopBottomPanel::top("top_bar").show(ctx, |ui| {
            ui.horizontal_wrapped(|ui| {
                ui.strong("OpenAstro CPS R20");
                ui.separator();
                if ui.button("Open File...").clicked() {
                    if let Some(path) = rfd::FileDialog::new()
                        .add_filter("Codeplug JSON", &["json"])
                        .pick_file()
                    {
                        self.load_from_path(&path);
                    }
                }
                let mut load_selected: Option<PathBuf> = None;
                if !self.backup_files.is_empty() {
                    let current = self
                        .backup_files
                        .get(self.selected_idx)
                        .cloned()
                        .unwrap_or_default();
                    egui::ComboBox::from_id_salt("archive_select")
                        .width(240.0)
                        .selected_text(current)
                        .show_ui(ui, |ui| {
                            for (idx, f) in self.backup_files.iter().enumerate() {
                                if ui.selectable_value(&mut self.selected_idx, idx, f).clicked() {
                                    load_selected = Some(self.backups_dir.join(f));
                                }
                            }
                        });
                }
                if let Some(p) = load_selected {
                    self.load_from_path(&p);
                }
                if ui.button("Save").clicked() {
                    self.save_active();
                }
                if ui.button("Save As...").clicked() {
                    self.save_as_dialog();
                }
                if ui.button("+ New XTS").clicked() {
                    self.create_new_codeplug(false);
                }
                if ui.button("+ New XTL").clicked() {
                    self.create_new_codeplug(true);
                }
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    ui.colored_label(
                        egui::Color32::from_rgb(248, 81, 73),
                        "RF Tuning Write-Protect: 0x82 Read-Only",
                    );
                });
            });
        });

        egui::TopBottomPanel::bottom("status_bar").show(ctx, |ui| {
            ui.horizontal(|ui| {
                ui.colored_label(egui::Color32::from_rgb(63, 185, 80), "Rust Native Engine");
                ui.separator();
                ui.label(&self.status_msg);
            });
        });

        egui::SidePanel::left("cps_tree")
            .default_width(230.0)
            .show(ctx, |ui| {
                ui.heading("Radio Configuration");
                ui.separator();
                if ui.selectable_label(self.pane == Pane::Info, "Radio Info & FLASHcode").clicked() {
                    self.pane = Pane::Info;
                }
                ui.horizontal(|ui| {
                    let arrow = if self.zones_expanded { "[-]" } else { "[+]" };
                    if ui.small_button(arrow).clicked() {
                        self.zones_expanded = !self.zones_expanded;
                    }
                    if ui
                        .selectable_label(
                            self.pane == Pane::Zones && self.zone_filter.is_none(),
                            "Zones & Channels",
                        )
                        .clicked()
                    {
                        self.pane = Pane::Zones;
                        self.zone_filter = None;
                    }
                });
                if self.zones_expanded {
                    if let Some(zones) = self
                        .codeplug
                        .as_ref()
                        .and_then(|c| c.get("zones"))
                        .and_then(|z| z.as_array())
                    {
                        ui.indent("zone_leaves", |ui| {
                            for (zi, z) in zones.iter().enumerate() {
                                let name = z
                                    .get("name")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("Zone");
                                let cnt = z
                                    .get("channels")
                                    .and_then(|v| v.as_array())
                                    .map(|a| a.len())
                                    .unwrap_or(0);
                                let selected =
                                    self.pane == Pane::Zones && self.zone_filter == Some(zi);
                                if ui
                                    .selectable_label(selected, format!("{} ({})", name, cnt))
                                    .clicked()
                                {
                                    self.pane = Pane::Zones;
                                    self.zone_filter = Some(zi);
                                }
                            }
                        });
                    }
                }
                if ui.selectable_label(self.pane == Pane::Personalities, "Trunking & Talkgroups").clicked() {
                    self.pane = Pane::Personalities;
                }
                if ui.selectable_label(self.pane == Pane::Buttons, "Buttons & Scan Lists").clicked() {
                    self.pane = Pane::Buttons;
                }
                if ui.selectable_label(self.pane == Pane::Adp, "Secure / ADP Keys").clicked() {
                    self.pane = Pane::Adp;
                }
                ui.add_space(8.0);
                ui.heading("Hardware & Tools");
                ui.separator();
                if ui.selectable_label(self.pane == Pane::FlashMap, "Flash / EEPROM Map").clicked() {
                    self.pane = Pane::FlashMap;
                }
                if ui.selectable_label(self.pane == Pane::Mobile, "Mobile XTL / PM (G-Opts)").clicked() {
                    self.pane = Pane::Mobile;
                }
                if ui.selectable_label(self.pane == Pane::Tools, "Tools (NAS / SDR Export)").clicked() {
                    self.pane = Pane::Tools;
                }
            });

        egui::CentralPanel::default().show(ctx, |ui| {
            let (fam, model_name) = self.detected_family();
            let (fam_text, guard_text, fam_color) = match fam {
                RadioFamily::Mobile => (
                    format!("[MOBILE] {} · G* Options · USB 0cad:1003/1010-1015", model_name),
                    "[GUARD] Cross-Flash Lock: MOBILE ONLY (Portable H*/XTS blocked)",
                    egui::Color32::from_rgb(210, 153, 34),
                ),
                _ => (
                    format!("[PORTABLE] {} · Q/H Options · USB 0cad:1001/1002", model_name),
                    "[GUARD] Cross-Flash Lock: PORTABLE ONLY (Mobile M*/XTL blocked)",
                    egui::Color32::from_rgb(88, 166, 255),
                ),
            };
            ui.group(|ui| {
                ui.horizontal(|ui| {
                    ui.colored_label(fam_color, fam_text);
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        ui.colored_label(fam_color, guard_text);
                    });
                });
            });
            ui.add_space(6.0);

            egui::ScrollArea::vertical().show(ui, |ui| match self.pane {
                Pane::Info => self.render_info_pane(ui),
                Pane::Zones => self.render_zones_pane(ui),
                Pane::Personalities => self.render_json_field_pane(ui, "Trunking Talkgroups & Systems", &["talkgroups", "sites", "systems"]),
                Pane::Buttons => self.render_buttons_pane(ui),
                Pane::Adp => self.render_adp_pane(ui),
                Pane::FlashMap => self.render_flash_map_pane(ui),
                Pane::Mobile => self.render_mobile_pane(ui),
                Pane::Tools => self.render_tools_pane(ui),
            });
        });
    }
}

impl OpenAstroApp {
    fn render_info_pane(&mut self, ui: &mut egui::Ui) {
        ui.heading("Loaded Radio Identity");
        if let Some(cp) = &self.codeplug {
            let summary = json!({
                "file": self.active_path.as_ref().and_then(|p| p.file_name()).and_then(|s| s.to_str()),
                "radio_model": cp.get("radio_model").or_else(|| cp.get("model")),
                "serial_number": cp.get("serial_number").or_else(|| cp.get("serial")),
                "bandsplit": cp.get("bandsplit"),
                "flashcode": cp.get("flashcode"),
                "zone_count": cp.get("zones").and_then(|z| z.as_array()).map(|a| a.len()).unwrap_or(0),
            });
            let text = serde_json::to_string_pretty(&summary).unwrap_or_default();
            ui.monospace(text);
        } else {
            ui.label("No codeplug loaded. Click Open File... or + New XTS / + New XTL.");
        }
        ui.add_space(10.0);
        ui.heading("FLASHcode Decoder (0x81:1006)");
        ui.horizontal(|ui| {
            if ui.text_edit_singleline(&mut self.fc_input).changed() {
                self.recompute_flashcode();
            }
            if ui.button("Decode / Check").clicked() {
                self.recompute_flashcode();
            }
            if ui.button("Max Non-UCM").clicked() {
                self.fc_input = "FBFFFFB7F3FF".to_string();
                self.recompute_flashcode();
            }
        });
        ui.monospace(&self.fc_output);
    }

    fn render_zones_pane(&mut self, ui: &mut egui::Ui) {
        ui.heading("Zones & Channels (Inline Editor)");
        ui.horizontal(|ui| {
            ui.label("Filter:");
            ui.text_edit_singleline(&mut self.chan_search);
            if ui.button("Show All").clicked() {
                self.chan_search.clear();
                self.zone_filter = None;
            }
            if ui.button("Save Changes to JSON").clicked() {
                self.save_active();
            }
        });
        ui.separator();

        let q = self.chan_search.trim().to_lowercase();
        let zone_filter = self.zone_filter;
        let Some(zones) = self
            .codeplug
            .as_mut()
            .and_then(|c| c.get_mut("zones"))
            .and_then(|z| z.as_array_mut())
        else {
            ui.label("No zones found in active codeplug.");
            return;
        };

        egui::Grid::new("chan_grid")
            .striped(true)
            .num_columns(5)
            .show(ui, |ui| {
                ui.strong("Zone");
                ui.strong("Channel Name");
                ui.strong("RX (MHz)");
                ui.strong("TX (MHz)");
                ui.strong("RX-Only");
                ui.end_row();

                for (zi, z) in zones.iter_mut().enumerate() {
                    if zone_filter.is_some() && zone_filter != Some(zi) {
                        continue;
                    }
                    let z_name = z
                        .get("name")
                        .and_then(|v| v.as_str())
                        .unwrap_or("Zone")
                        .to_string();
                    let Some(chans) = z.get_mut("channels").and_then(|c| c.as_array_mut()) else {
                        continue;
                    };
                    for ch in chans.iter_mut() {
                        let c_name = ch.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();
                        let rx_val = ch.get("rx_frequency").and_then(|v| v.as_f64()).unwrap_or(0.0);
                        let tx_val = ch.get("tx_frequency").and_then(|v| v.as_f64()).unwrap_or(0.0);
                        if !q.is_empty()
                            && !format!("{} {} {} {}", z_name, c_name, rx_val, tx_val)
                                .to_lowercase()
                                .contains(&q)
                        {
                            continue;
                        }

                        ui.label(&z_name);
                        let mut name_buf = c_name;
                        if ui.text_edit_singleline(&mut name_buf).changed() {
                            if let Some(obj) = ch.as_object_mut() {
                                obj.insert("name".to_string(), json!(name_buf));
                            }
                        }
                        let mut rx_buf = format!("{:.4}", rx_val);
                        if ui.text_edit_singleline(&mut rx_buf).changed() {
                            if let Ok(parsed) = rx_buf.trim().parse::<f64>() {
                                if let Some(obj) = ch.as_object_mut() {
                                    obj.insert("rx_frequency".to_string(), json!(parsed));
                                }
                            }
                        }
                        let mut tx_buf = format!("{:.4}", tx_val);
                        if ui.text_edit_singleline(&mut tx_buf).changed() {
                            if let Ok(parsed) = tx_buf.trim().parse::<f64>() {
                                if let Some(obj) = ch.as_object_mut() {
                                    obj.insert("tx_frequency".to_string(), json!(parsed));
                                }
                            }
                        }
                        let mut rxo = ch.get("rx_only").and_then(|v| v.as_bool()).unwrap_or(false);
                        if ui.checkbox(&mut rxo, "RX-Only").changed() {
                            if let Some(obj) = ch.as_object_mut() {
                                obj.insert("rx_only".to_string(), json!(rxo));
                            }
                        }
                        ui.end_row();
                    }
                }
            });
    }

    fn render_json_field_pane(&self, ui: &mut egui::Ui, title: &str, keys: &[&str]) {
        ui.heading(title);
        if let Some(cp) = &self.codeplug {
            let mut map = serde_json::Map::new();
            for &k in keys {
                map.insert(k.to_string(), cp.get(k).cloned().unwrap_or(json!([])));
            }
            ui.monospace(serde_json::to_string_pretty(&Value::Object(map)).unwrap_or_default());
        } else {
            ui.label("Load a codeplug first.");
        }
    }

    fn render_buttons_pane(&mut self, ui: &mut egui::Ui) {
        ui.heading("Button Assignments (0x0016 Short / 0x0017 Long Press)");
        ui.label("Writes the conventional button token arrays. Save persists to the open JSON.");
        ui.separator();

        let Some(doc) = self.codeplug.clone() else {
            ui.label("Load a codeplug first.");
            return;
        };
        let (tables, _present) = match button_table::parse_tables(&doc) {
            Ok(v) => v,
            Err(e) => {
                ui.label(format!("No button tables: {e} (use a *_structural.json dump)."));
                return;
            }
        };
        let short = button_table::tokens_for(&tables, false).map(|t| t.tokens.clone());
        let long = button_table::tokens_for(&tables, true).map(|t| t.tokens.clone());
        let names: Vec<&str> = button_table::FUNCTION_TOKENS.iter().map(|(n, _)| *n).collect();

        // Stage edits per (slug, long) then commit on Save.
        let mut staged: Vec<(usize, bool, u8)> = Vec::new();
        egui::Grid::new("btn_grid").striped(true).num_columns(3).show(ui, |ui| {
            ui.strong("Control");
            ui.strong("Short Press");
            ui.strong("Long Press");
            ui.end_row();
            for (slug, idx, desc) in button_table::BUTTON_POSITIONS {
                ui.label(*desc);
                for (long_press, tbl) in [(false, &short), (true, &long)] {
                    match tbl.as_ref().and_then(|t| t.get(*idx).copied()) {
                        None => { ui.label("-"); }
                        Some(cur) => {
                            let key = (slug.to_string(), *idx, long_press);
                            let mut sel = self.btn_sel.get(&key).copied().unwrap_or(cur);
                            egui::ComboBox::from_id_salt(format!("{}_{}", slug, long_press))
                                .width(150.0)
                                .selected_text(button_table::function_name(sel))
                                .show_ui(ui, |ui| {
                                    for n in &names {
                                        if let Some(tok) = button_table::function_token(n) {
                                            ui.selectable_value(&mut sel, tok, *n);
                                        }
                                    }
                                });
                            if sel != cur {
                                staged.push((*idx, long_press, sel));
                            }
                            self.btn_sel.insert(key, sel);
                        }
                    }
                }
                ui.end_row();
            }
        });
        if ui.button("Save Changes to JSON").clicked() {
            for (idx, long_press, tok) in staged {
                if let Some(doc) = self.codeplug.as_mut() {
                    if let Some((tables, _)) = button_table::parse_tables(doc).ok() {
                        if let Some(tbl) = button_table::tokens_for(&tables, long_press) {
                            let (si, mut toks) = (tbl.stream_index, tbl.tokens.clone());
                            toks[idx] = tok;
                            if let Some(hexs) = doc["streams"][si]["decrypted_hex"].as_str() {
                                if let Ok(new_hex) = button_table::rewrite_stream_hex(hexs, &toks) {
                                    doc["streams"][si]["decrypted_hex"] = json!(new_hex);
                                }
                            }
                        }
                    }
                }
            }
            self.save_active();
        }

        ui.separator();
        ui.heading("Scan List (0x0049 / 0x0FF1)");
        let state = self.codeplug.as_ref().map(scan_link::state);
        match state {
            Some(st) => {
                let members = st["members"].as_array().map(|a| a.len()).unwrap_or(0);
                ui.label(format!("Members: {members}. Personalities linked: {} of {}.",
                    st["personalities_linked"].as_array().map(|a| a.len()).unwrap_or(0),
                    st["personalities_total"].as_u64().unwrap_or(0)));
                if let Some(probs) = st["problems"].as_array() {
                    for p in probs {
                        ui.colored_label(egui::Color32::from_rgb(210, 153, 34), format!("[!] {}", p.as_str().unwrap_or("")));
                    }
                }
                if st["scan_ready"].as_bool() == Some(true) {
                    ui.colored_label(egui::Color32::from_rgb(63, 185, 80), "Scan will engage.");
                }
            }
            None => { ui.label("Load a codeplug first."); }
        }
        ui.horizontal(|ui| {
            ui.label("Zone:");
            ui.text_edit_singleline(&mut self.scan_zone);
            ui.label("Channels (blank = whole zone):");
            ui.text_edit_singleline(&mut self.scan_chans);
            if ui.button("Scan Whole Zone").clicked() {
                let zone: usize = self.scan_zone.trim().parse().unwrap_or(1);
                let chans: Vec<u8> = self.scan_chans.split(',')
                    .filter_map(|c| c.trim().parse::<u64>().ok())
                    .filter(|n| *n >= 1)
                    .map(|n| (n - 1) as u8)
                    .collect();
                if let Some(doc) = self.codeplug.as_mut() {
                    match scan_link::link(doc, zone.max(1) - 1, &chans) {
                        Ok(_) => { self.save_active(); self.status_msg = "Scan list wired.".into(); }
                        Err(e) => self.status_msg = format!("Scan link failed: {e}"),
                    }
                }
            }
        });
    }

    fn render_adp_pane(&mut self, ui: &mut egui::Ui) {
        ui.heading("Secure / ADP 40-bit RC4 Keys (0x80:0x005D)");
        ui.horizontal(|ui| {
            ui.label("Name:");
            ui.text_edit_singleline(&mut self.adp_name);
            ui.label("10-Hex Key:");
            ui.text_edit_singleline(&mut self.adp_hex);
            if ui.button("Add 40-bit ADP Key").clicked() {
                let clean: String = self.adp_hex.chars().filter(|c| c.is_ascii_hexdigit()).collect();
                if clean.len() != 10 {
                    self.status_msg = "ADP key must be exactly 10 hex chars (40-bit RC4).".to_string();
                } else if let Some(cp) = self.codeplug.as_mut().and_then(|c| c.as_object_mut()) {
                    let arr = cp
                        .entry("encryption_keys")
                        .or_insert_with(|| json!([]))
                        .as_array_mut();
                    if let Some(keys) = arr {
                        let next_id = keys.len() + 1;
                        keys.push(json!({
                            "key_id": next_id,
                            "name": self.adp_name,
                            "algorithm": "ADP",
                            "key_data": clean.to_uppercase()
                        }));
                        self.save_active();
                    }
                }
            }
        });
        if let Some(cp) = &self.codeplug {
            let keys = cp.get("encryption_keys").cloned().unwrap_or(json!([]));
            ui.monospace(serde_json::to_string_pretty(&keys).unwrap_or_default());
        }
    }

    fn render_flash_map_pane(&self, ui: &mut egui::Ui) {
        ui.heading("Hardware Partition Safety Map");
        ui.label("0x80 Codeplug Flash (384 KB): Read & Write — channels, zones, scan lists, ADP keys.");
        ui.label("0x81 EEPROM Identity (16 KB): Locked by Default — serial & FLASHcode (--unlock-81 required).");
        ui.colored_label(
            egui::Color32::from_rgb(248, 81, 73),
            "0x82 RF Tuning / Soft-Pots (5 KB): STRICTLY READ-ONLY — hard-blocked in OpenAstro.",
        );
        ui.label("0x85 Hardware Metadata: Read-Only.");
    }

    fn render_mobile_pane(&self, ui: &mut egui::Ui) {
        ui.heading("Mobile XTL 1500 / 2500 / 5000 & PM 1500 (G* Options)");
        ui.label("Schema: schema/mobile_flashcode_options.json (73 Mobile G* options from PatMobDepot R15.00.00).");
        ui.label("Hardware Map: schema/mobile_hardware_map.json (60 mobile model & control-head strings).");
        ui.label("Control Heads (schema/field_layouts.json): O5 (14-btn color), M5 (8-btn), W3 (HHCH), W4, W5, W7, W9.");
        ui.label("Peripherals: Siren/PA (DEK), Dual-Radio/Dual-Head CAN/SB9600, Ignition Sense, 10-110W RF power tiers.");
        ui.label("Simulator test (no physical XTL needed yet): python tools/virtual_radio.py --xtl");
    }

    fn render_tools_pane(&mut self, ui: &mut egui::Ui) {
        ui.heading("Non-Affiliate Scan (NAS) RX-Only Channel Builder");
        ui.horizontal(|ui| {
            ui.label("Name:");
            ui.text_edit_singleline(&mut self.nas_name);
            ui.label("RX MHz:");
            ui.text_edit_singleline(&mut self.nas_rx);
            if ui.button("Add RX-Only NAS Channel").clicked() {
                if let Ok(rx) = self.nas_rx.trim().parse::<f64>() {
                    if let Some(chans) = self
                        .codeplug
                        .as_mut()
                        .and_then(|c| c.get_mut("zones"))
                        .and_then(|z| z.get_mut(0))
                        .and_then(|z| z.get_mut("channels"))
                        .and_then(|c| c.as_array_mut())
                    {
                        let next_num = chans.len() + 1;
                        chans.push(json!({
                            "channel_number": next_num,
                            "name": self.nas_name,
                            "rx_frequency": rx,
                            "tx_frequency": 0.0,
                            "voice_type": "P25",
                            "rx_nac": "$293",
                            "rx_only": true
                        }));
                        self.save_active();
                    }
                }
            }
        });
        ui.add_space(10.0);
        ui.heading("DSD-FME SDR Export Preview");
        if let Some(cp) = &self.codeplug {
            let mut csv = String::from("zone,channel,name,rx_mhz,tx_mhz,mode,rx_only\n");
            if let Some(zones) = cp.get("zones").and_then(|z| z.as_array()) {
                for z in zones {
                    let zn = z.get("name").and_then(|v| v.as_str()).unwrap_or("");
                    if let Some(chans) = z.get("channels").and_then(|c| c.as_array()) {
                        for c in chans {
                            csv.push_str(&format!(
                                "{},{},{},{},{},{},{}\n",
                                zn,
                                c.get("channel_number").and_then(|v| v.as_u64()).unwrap_or(0),
                                c.get("name").and_then(|v| v.as_str()).unwrap_or(""),
                                c.get("rx_frequency").and_then(|v| v.as_f64()).unwrap_or(0.0),
                                c.get("tx_frequency").and_then(|v| v.as_f64()).unwrap_or(0.0),
                                c.get("voice_type").and_then(|v| v.as_str()).unwrap_or(""),
                                c.get("rx_only").and_then(|v| v.as_bool()).unwrap_or(false),
                            ));
                        }
                    }
                }
            }
            ui.monospace(csv);
        }
    }
}

fn find_backups_dir() -> Option<PathBuf> {
    for cand in ["backups", "../backups", "../../backups"] {
        let p = Path::new(cand);
        if p.is_dir() {
            return Some(p.to_path_buf());
        }
    }
    None
}

fn list_backup_json_files(dir: &Path) -> Vec<String> {
    let mut files = Vec::new();
    if let Ok(entries) = std::fs::read_dir(dir) {
        for e in entries.flatten() {
            if let Some(name) = e.file_name().to_str() {
                if name.ends_with(".json") {
                    files.push(name.to_string());
                }
            }
        }
    }
    files.sort();
    files
}

pub fn run_desktop_gui() -> anyhow::Result<()> {
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([1180.0, 760.0])
            .with_title("OpenAstro CPS R20 — ASTRO 25 Portable & Mobile"),
        ..Default::default()
    };
    eframe::run_native(
        "OpenAstro CPS R20",
        options,
        Box::new(|_cc| Ok(Box::new(OpenAstroApp::new()))),
    )
    .map_err(|e| anyhow::anyhow!("Failed to start native GUI: {}", e))
}
