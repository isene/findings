//! findings: the candidates a search found in public raw data, what killed
//! the rest, and how far to trust it. It only reads what the search step
//! (run.py) wrote to ~/.findings/<dataset>/; it never searches itself.

use crust::style;
use crust::{seq, Crust, Cursor, Input, Pane, Popup};
use serde_json::Value;
use std::io::Write;
use std::path::{Path, PathBuf};

const VERSION: &str = env!("CARGO_PKG_VERSION");
const RUST_RGB: (u8, u8, u8) = (222, 120, 60);
const ERR_RGB: (u8, u8, u8) = (230, 110, 100);
/// The views: every candidate, the open ones, then each fate.
const VIEWS: [&str; 5] = ["open", "known", "chance", "fault", "all"];
const LIST_W: u16 = 50;

fn fate_rgb(fate: &str) -> (u8, u8, u8) {
    match fate {
        "seen again" => (120, 220, 120),
        "not confirmed" => (240, 190, 80),
        "known" => (110, 160, 240),
        "chance" => (150, 150, 160),
        "fault" => (220, 110, 100),
        "open" => (240, 200, 90),
        _ => (200, 200, 200),
    }
}

fn kind_rgb(kind: &str) -> (u8, u8, u8) {
    match kind {
        "transit" => (150, 200, 255),
        "single" => (230, 160, 230),
        _ => (200, 200, 140),
    }
}

struct Dataset {
    name: String,
    title: String,
    card: String,
    trust: Value,
    run: Value,
    ledger: Vec<Value>,
}

struct App {
    sets: Vec<Dataset>,
    set: usize,
    view: usize,
    sel: usize,
    top: usize,
    status: Option<(String, (u8, u8, u8))>,
}

fn home() -> PathBuf {
    if let Ok(h) = std::env::var("FINDINGS_HOME") {
        return PathBuf::from(h);
    }
    PathBuf::from(std::env::var("HOME").unwrap_or_default()).join(".findings")
}

fn read_json(p: &Path) -> Value {
    std::fs::read_to_string(p)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or(Value::Null)
}

fn load() -> Vec<Dataset> {
    let mut out = Vec::new();
    let Ok(dir) = std::fs::read_dir(home()) else { return out };
    for e in dir.flatten() {
        let d = e.path();
        if !d.join("card.yaml").exists() {
            continue;
        }
        let card = std::fs::read_to_string(d.join("card.yaml")).unwrap_or_default();
        let title = card
            .lines()
            .find_map(|l| l.strip_prefix("title:"))
            .map(|t| t.trim().to_string())
            .unwrap_or_default();
        let ledger = std::fs::read_to_string(d.join("ledger.jsonl"))
            .unwrap_or_default()
            .lines()
            .filter_map(|l| serde_json::from_str(l).ok())
            .collect();
        out.push(Dataset {
            name: e.file_name().to_string_lossy().into_owned(),
            title,
            card,
            trust: read_json(&d.join("trust.json")),
            run: read_json(&d.join("run.json")),
            ledger,
        });
    }
    out.sort_by(|a, b| a.name.cmp(&b.name));
    out
}

fn s<'a>(v: &'a Value, k: &str) -> &'a str {
    v.get(k).and_then(Value::as_str).unwrap_or("")
}

fn f(v: &Value, k: &str) -> Option<f64> {
    v.get(k).and_then(Value::as_f64)
}

fn in_view(c: &Value, view: usize) -> bool {
    let fate = s(c, "fate");
    match VIEWS[view] {
        "open" => fate == "seen again" || fate == "not confirmed",
        "all" => true,
        v => fate == v,
    }
}

impl App {
    fn ds(&self) -> Option<&Dataset> {
        self.sets.get(self.set)
    }

    fn list(&self) -> Vec<&Value> {
        self.ds()
            .map(|d| d.ledger.iter().filter(|c| in_view(c, self.view)).collect())
            .unwrap_or_default()
    }

    fn cur(&self) -> Option<&Value> {
        self.list().get(self.sel).copied()
    }

    fn count(&self, view: usize) -> usize {
        self.ds()
            .map(|d| d.ledger.iter().filter(|c| in_view(c, view)).count())
            .unwrap_or(0)
    }

    fn step(&mut self, by: isize) {
        let n = self.list().len();
        if n == 0 {
            return;
        }
        self.sel = (self.sel as isize + by).clamp(0, n as isize - 1) as usize;
    }

    fn say(&mut self, msg: &str, rgb: (u8, u8, u8)) {
        self.status = Some((msg.to_string(), rgb));
    }
}

fn main() {
    let mut args = std::env::args().skip(1);
    if let Some(a) = args.next() {
        match a.as_str() {
            "-v" | "--version" => println!("findings {VERSION}"),
            _ => {
                println!("findings: what a search found in public raw data (Fe2O3 suite)");
                println!();
                println!("Usage: findings");
                println!();
                println!("Reads ~/.findings/<dataset>/ (or $FINDINGS_HOME): the ledger of");
                println!("candidates, how each one died or lived, and how many known findings");
                println!("the search found again. The search step itself is run.py in the");
                println!("repo; it runs on a server or a plugged-in laptop, never on battery.");
            }
        }
        return;
    }

    let mut app = App { sets: load(), set: 0, view: 0, sel: 0, top: 0, status: None };
    // Start on the open candidates, or on everything when none is open.
    if app.count(0) == 0 {
        app.view = VIEWS.len() - 1;
    }

    Crust::init();
    Crust::set_app_identity("findings");
    Crust::clear_screen();
    let (_, rows) = Crust::terminal_size();
    let mut footer = Pane::new(1, rows, 1, 1, 250, 236);
    footer.scroll = false;
    draw(&mut app, &mut footer);

    loop {
        let Some(key) = Input::getchr(None) else { continue };
        let page = (Crust::terminal_size().1.saturating_sub(4)) as isize;
        match key.as_str() {
            "q" | "Q" | "ESC" => break,
            "UP" => app.step(-1),
            "DOWN" => app.step(1),
            "PgUP" => app.step(-page),
            "PgDOWN" => app.step(page),
            "HOME" => app.sel = 0,
            "END" => app.step(isize::MAX / 2),
            "RIGHT" | "LEFT" => {
                let n = VIEWS.len();
                app.view = if key == "RIGHT" { (app.view + 1) % n } else { (app.view + n - 1) % n };
                (app.sel, app.top) = (0, 0);
            }
            "TAB" | "S-TAB" if app.sets.len() > 1 => {
                let n = app.sets.len();
                app.set = if key == "TAB" { (app.set + 1) % n } else { (app.set + n - 1) % n };
                (app.sel, app.top) = (0, 0);
            }
            "c" => {
                if let Some(d) = app.ds() {
                    popup(&format!("{}\n\n{}", style::bold(&d.name), d.card));
                }
                Crust::clear_screen();
            }
            "t" => {
                if let Some(d) = app.ds() {
                    popup(&trust_text(d));
                }
                Crust::clear_screen();
            }
            "R" => {
                let (set, view, sel) = (app.set, app.view, app.sel);
                app.sets = load();
                app.set = set.min(app.sets.len().saturating_sub(1));
                app.view = view;
                app.sel = sel;
                app.step(0);
                app.say("read again", (140, 220, 140));
                Crust::clear_screen();
            }
            // Ctrl+A, as in every Fe2O3 app: a full Claude session about
            // what is on screen.
            "C-A" => {
                let ctx = claude_context(&app);
                if !crust::claude_session(
                    "findings",
                    "I am in findings, my app that looks for what nobody reported in public raw data.",
                    &ctx,
                ) {
                    app.say("claude is not on the PATH", ERR_RGB);
                }
                Crust::clear_screen();
            }
            "?" => {
                popup(&help_text());
                Crust::clear_screen();
            }
            "r" | "C-L" | "RESIZE" => Crust::clear_screen(),
            _ => {}
        }
        draw(&mut app, &mut footer);
    }

    Crust::cleanup();
    Crust::clear_screen();
}

fn popup(text: &str) {
    let (cols, rows) = Crust::terminal_size();
    let mut p = Popup::centered(cols.saturating_sub(8).min(96), rows.saturating_sub(4).min(40), 252, 234);
    p.view(&crust::key_help(text));
}

fn draw(app: &mut App, footer: &mut Pane) {
    let (cols, rows) = Crust::terminal_size();
    if cols != footer.w || rows != footer.y {
        footer.w = cols;
        footer.y = rows;
        footer.full_refresh();
        Crust::clear_screen();
    }
    let mut out = String::new();
    header(app, cols, &mut out);
    tabs(app, cols, &mut out);
    if app.sets.is_empty() {
        out.push_str(&format!(
            "{}{}",
            Cursor::at(3, 4),
            style::dim("Nothing searched yet. Run the search step from the repo: uv run run.py kepler")
        ));
    } else {
        list(app, cols, rows, &mut out);
        detail(app, cols, rows, &mut out);
    }
    print!("{out}");
    let help = if let Some((msg, rgb)) = app.status.take() {
        style::rgb(&format!(" {msg}"), Some(rgb), None, "")
    } else {
        style::dim(&crust::key_help(
            "↑↓ move · ←→ view · Tab dataset · c card · t trust · R read again · ^A claude · ? help · q",
        ))
        .to_string()
    };
    footer.say(&crust::with_version(&help, footer.w as usize, "findings", VERSION));
    print!("{}", Cursor::hide_seq());
    std::io::stdout().flush().ok();
}

fn header(app: &App, cols: u16, out: &mut String) {
    const BAR: (u8, u8, u8) = (38, 38, 38);
    let bg = style::set_bg_rgb(BAR.0, BAR.1, BAR.2);
    let armed = |t: &str| t.replace(style::RESET, &format!("{}{}", style::RESET, bg));
    let (name, title, right) = match app.ds() {
        Some(d) => (d.name.clone(), d.title.clone(), trust_line(d)),
        None => (String::new(), String::new(), String::new()),
    };
    let left = format!(
        " {}  {}  {} ",
        style::rgb("findings", Some(RUST_RGB), None, "b"),
        style::rgb(&name, Some((255, 220, 140)), None, "b"),
        style::dim(&title)
    );
    let pad = (cols as usize).saturating_sub(crust::display_width(&left) + crust::display_width(&right));
    let line = format!("{bg}{}{}{}", armed(&left), " ".repeat(pad.max(1)), armed(&right));
    out.push_str(&format!(
        "{}{}{}{}",
        Cursor::at(1, 1),
        crust::truncate_ansi(&line, cols as usize),
        style::RESET,
        seq::ERASE_EOL
    ));
}

/// "found again 61% (123 of 201)", or how far a running search has come.
fn trust_line(d: &Dataset) -> String {
    let t = &d.trust;
    let mut parts = Vec::new();
    if let (Some(done), Some(of)) = (f(&d.run, "done"), f(&d.run, "of")) {
        if done < of {
            parts.push(style::rgb(&format!("searching {done:.0} of {of:.0}"), Some((240, 190, 80)), None, ""));
        }
    }
    if let (Some(found), Some(all)) = (f(t, "found_again"), f(t, "findable")) {
        let share = if all > 0.0 { format!("{:.0}%", 100.0 * found / all) } else { "—".into() };
        let rgb = if all > 0.0 && found / all >= 0.5 { (120, 220, 120) } else { (240, 190, 80) };
        parts.push(format!(
            "found again {} ({found:.0} of {all:.0} known)",
            style::rgb(&share, Some(rgb), None, "b")
        ));
        if let Some(n) = f(t, "slices") {
            parts.push(format!("{n:.0} slices"));
        }
    } else if parts.is_empty() {
        parts.push("not judged yet".into());
    }
    format!("{} ", parts.join("  ·  "))
}

fn tabs(app: &App, cols: u16, out: &mut String) {
    let mut line = String::from(" ");
    for (i, v) in VIEWS.iter().enumerate() {
        let label = format!(" {v} {} ", app.count(i));
        let rgb = fate_rgb(v);
        line.push_str(&if i == app.view {
            style::rgb(&label, Some((20, 20, 20)), Some(rgb), "b")
        } else {
            style::rgb(&label, Some(rgb), None, "")
        });
        line.push(' ');
    }
    out.push_str(&format!(
        "{}{}{}",
        Cursor::at(1, 2),
        crust::truncate_ansi(&line, cols as usize),
        seq::ERASE_EOL
    ));
}

fn list(app: &mut App, cols: u16, rows: u16, out: &mut String) {
    let w = LIST_W.min(cols / 2) as usize;
    let h = rows.saturating_sub(3) as usize;
    let n = app.list().len();
    if app.sel < app.top {
        app.top = app.sel;
    } else if app.sel >= app.top + h {
        app.top = app.sel + 1 - h;
    }
    let items = app.list();
    for row in 0..h {
        let i = app.top + row;
        let line = match items.get(i) {
            Some(c) => {
                let what = match s(c, "kind") {
                    "transit" => format!("{:>8} d", fmt(f(c, "period").unwrap_or(0.0))),
                    "single" => "lone dip".into(),
                    _ => "odd star".into(),
                };
                let text = format!(" {:<16} {:<10} {:>7}", s(c, "id"), what, format!("{:.1}", f(c, "snr").unwrap_or(0.0)));
                let text: String = text.chars().take(w.saturating_sub(3)).collect();
                let dot = style::rgb("●", Some(fate_rgb(s(c, "fate"))), None, "");
                let body = if i == app.sel {
                    style::rgb(&format!("{text:<width$}", width = w - 3), Some((20, 20, 20)), Some(kind_rgb(s(c, "kind"))), "")
                } else {
                    style::rgb(&text, Some(kind_rgb(s(c, "kind"))), None, "")
                };
                format!(" {dot}{body}")
            }
            None if i == 0 && n == 0 => style::dim("  nothing here"),
            None => String::new(),
        };
        out.push_str(&format!("{}{}{}", Cursor::at(1, (row + 3) as u16), crust::truncate_ansi(&line, w), seq::ERASE_EOL));
    }
}

fn detail(app: &App, cols: u16, rows: u16, out: &mut String) {
    let x = LIST_W.min(cols / 2) + 2;
    let w = cols.saturating_sub(x + 1) as usize;
    let mut lines: Vec<String> = Vec::new();
    match app.cur() {
        None => lines.push(style::dim("No candidate in this view.")),
        Some(c) => {
            let fate = s(c, "fate");
            lines.push(format!(
                "{}  {}",
                style::rgb(s(c, "id"), Some(kind_rgb(s(c, "kind"))), None, "b"),
                style::rgb(fate, Some(fate_rgb(fate)), None, "b")
            ));
            if !s(c, "why").is_empty() {
                lines.push(style::rgb(s(c, "why"), Some(fate_rgb(fate)), None, ""));
            }
            lines.push(String::new());
            lines.extend(numbers(c));
            lines.push(String::new());
            // The tests in the order they ran: cheapest kill first.
            for k in ["fault", "known", "chance", "second", "outlier"] {
                if let Some(v) = c.get("tests").and_then(|t| t.get(k)).and_then(Value::as_str) {
                    lines.push(format!("{} {v}", style::dim(&format!("{k:<8}"))));
                }
            }
            lines.push(String::new());
            let ph = (rows as usize).saturating_sub(lines.len() + 8).clamp(4, 10);
            match c.get("curve").and_then(Value::as_array) {
                Some(curve) if !curve.is_empty() => {
                    lines.push(style::dim("The dip, three durations each side:"));
                    lines.extend(draw_curve(curve, w.saturating_sub(2).min(64), ph, fate_rgb(fate)));
                }
                _ => lines.push(style::dim("No dip to draw.")),
            }
            lines.push(String::new());
            lines.push(style::dim(&format!("Show it again: {}", s(c, "show"))));
        }
    }
    let h = rows.saturating_sub(3) as usize;
    for row in 0..h {
        let line = lines.get(row).map(String::as_str).unwrap_or("");
        out.push_str(&format!("{}{}{}", Cursor::at(x, (row + 3) as u16), crust::truncate_ansi(line, w), seq::ERASE_EOL));
    }
}

fn numbers(c: &Value) -> Vec<String> {
    let mut a = Vec::new();
    if let Some(p) = f(c, "period") {
        a.push(format!("every {} days", fmt(p)));
    }
    if let Some(d) = f(c, "depth_ppm") {
        a.push(format!("{} ppm deep", fmt(d)));
    }
    if let Some(d) = f(c, "duration") {
        a.push(format!("{:.1} hours", d * 24.0));
    }
    if let Some(n) = f(c, "dips").filter(|n| *n > 1.0) {
        a.push(format!("{n:.0} dips"));
    }
    let mut b = vec![format!("signal {:.1}", f(c, "snr").unwrap_or(0.0))];
    if let Some(st) = f(c, "strength").filter(|x| *x > 0.0) {
        b.push(format!("strength {st:.2}"));
    }
    b.push(format!("{} {}", s(c, "kind"), slice_label(c)));
    vec![a.join(" · "), b.join(" · ")]
}

fn slice_label(c: &Value) -> String {
    match c.get("slice") {
        Some(Value::Number(n)) => format!("in KIC {n}"),
        Some(Value::String(t)) => format!("in {t}"),
        _ => String::new(),
    }
}

/// The binned curve as braille dots, brightness up, the dip going down.
fn draw_curve(curve: &[Value], w: usize, h: usize, rgb: (u8, u8, u8)) -> Vec<String> {
    let vals: Vec<Option<f64>> = curve.iter().map(Value::as_f64).collect();
    let got: Vec<f64> = vals.iter().flatten().copied().collect();
    if got.is_empty() || w < 4 {
        return vec![style::dim("No dip to draw.")];
    }
    let lo = got.iter().copied().fold(f64::INFINITY, f64::min);
    let hi = got.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let span = (hi - lo).max(1e-9);
    let mut c = plot::canvas::BrailleCanvas::new(w, h);
    let (pw, ph) = (c.px_width(), c.px_height());
    let color = Some(rgb_to_256(rgb));
    let n = vals.len().max(2);
    // Values are ppm below normal: zero at the top, the dip lower down.
    let row = |v: f64| ((v - lo) / span) * (ph - 1) as f64;
    let mut last: Option<(usize, f64)> = None;
    for (i, v) in vals.iter().enumerate() {
        let Some(v) = v else {
            last = None;
            continue;
        };
        let x = i * (pw - 1) / (n - 1);
        let (x0, y0) = last.unwrap_or((x, row(*v)));
        // A line from the last point, one dot column at a time.
        for xx in x0..=x {
            let t = if x > x0 { (xx - x0) as f64 / (x - x0) as f64 } else { 1.0 };
            let y = y0 + (row(*v) - y0) * t;
            let prev = if xx > x0 { y0 + (row(*v) - y0) * ((xx - 1 - x0) as f64 / (x - x0).max(1) as f64) } else { y };
            for yy in prev.min(y).round() as usize..=prev.max(y).round() as usize {
                c.set_dot(xx, yy, color);
            }
        }
        last = Some((x, row(*v)));
    }
    let mut out: Vec<String> = c.render().lines().map(String::from).collect();
    out.push(style::dim(&format!("{:.0} ppm below normal at the bottom", hi)));
    out
}

fn rgb_to_256((r, g, b): (u8, u8, u8)) -> u8 {
    let q = |v: u8| ((v as u16 * 5 + 127) / 255) as u8;
    16 + 36 * q(r) + 6 * q(g) + q(b)
}

fn fmt(v: f64) -> String {
    let a = v.abs();
    if a >= 1000.0 {
        format!("{v:.0}")
    } else if a >= 100.0 {
        format!("{v:.1}")
    } else if a >= 10.0 {
        format!("{v:.2}")
    } else {
        format!("{v:.4}")
    }
}

fn trust_text(d: &Dataset) -> String {
    let t = &d.trust;
    if t.is_null() {
        return format!("{}\n\nNot judged yet.", style::bold(&d.name));
    }
    let mut o = format!("{}  {}\n\n", style::bold(&d.name), style::dim(&d.title));
    o.push_str("The search never saw the known findings. Of those it could have\nfound, it found again:\n\n");
    if let Some(rows) = t.get("by_depth").and_then(Value::as_array) {
        for r in rows {
            let r = r.as_array().cloned().unwrap_or_default();
            let label = r.first().and_then(Value::as_str).unwrap_or("");
            let got = r.get(1).and_then(Value::as_f64).unwrap_or(0.0);
            let all = r.get(2).and_then(Value::as_f64).unwrap_or(0.0);
            let share = if all > 0.0 { format!("{:.0}%", 100.0 * got / all) } else { "—".into() };
            o.push_str(&format!("  {label:<18} {got:>4.0} of {all:<4.0} {share}\n"));
        }
    }
    o.push_str(&format!(
        "  {:<18} {:>4.0} of {:<4.0}\n\n",
        "all",
        f(t, "found_again").unwrap_or(0.0),
        f(t, "findable").unwrap_or(0.0)
    ));
    if let Some(c) = t.get("chance_snr") {
        o.push_str(&format!(
            "Chance alone, from the upside-down curves, reaches a signal of\n  {:.1} for repeating dips and {:.1} for lone dips.\n\n",
            f(c, "transit").unwrap_or(0.0),
            f(c, "single").unwrap_or(0.0)
        ));
    }
    if let Some(fates) = t.get("fates") {
        o.push_str("Candidates by fate:\n");
        for k in ["seen again", "not confirmed", "known", "chance", "fault"] {
            o.push_str(&format!(
                "  {} {}\n",
                style::rgb(&format!("{k:<14}"), Some(fate_rgb(k)), None, ""),
                f(fates, k).unwrap_or(0.0)
            ));
        }
    }
    o.push_str(&format!(
        "\n{} slices searched, {} with no data. Judged {}.",
        f(t, "slices").unwrap_or(0.0),
        f(t, "missing").unwrap_or(0.0),
        s(t, "judged").get(..16).unwrap_or("").replace('T', " ") + " UTC"
    ));
    o
}

fn help_text() -> String {
    format!(
        "{}\n\n  \
         A search looked through public raw data for things nobody reported.\n  \
         Each candidate met three kills, cheapest first: a fault in the\n  \
         instrument, a known finding, or chance. The few left get a second\n  \
         look, then wait here for an expert.\n\n  \
         VIEWS (← →)\n    \
           open      alive: seen again, or not confirmed yet\n    \
           known     explained by a known finding\n    \
           chance    no stronger than what upside-down curves give\n    \
           fault     next to a flagged event, a gap, or a time when many dip\n    \
           all       everything\n\n  \
         KEYS\n    \
           ↑ ↓ PgUp PgDn   move\n    \
           Tab             the next dataset\n    \
           c               the dataset's card: data, description, known findings\n    \
           t               the trust: how many known findings were found again\n    \
           R               read the files again, after a run\n    \
           Ctrl-A          a full Claude session about this candidate\n    \
           ? q             this help · quit\n\n  \
         The search step is run.py in the repo. It writes ~/.findings/.\n\n  \
         {}",
        style::rgb(&format!("findings v{VERSION}"), Some(RUST_RGB), None, "b"),
        style::dim("ESC or q closes this.")
    )
}

fn claude_context(app: &App) -> String {
    let Some(d) = app.ds() else { return "No dataset searched yet.".into() };
    let mut ctx = format!("Dataset: {} ({}).\n", d.name, d.title);
    ctx.push_str(&format!("Trust: {}\n", serde_json::to_string(&d.trust).unwrap_or_default()));
    if let Some(c) = app.cur() {
        let mut c = c.clone();
        if let Some(o) = c.as_object_mut() {
            o.remove("curve");
        }
        ctx.push_str(&format!(
            "\nThe candidate on screen, as the search step wrote it:\n{}\n",
            serde_json::to_string_pretty(&c).unwrap_or_default()
        ));
    }
    ctx.push_str(&format!(
        "\nThe dataset's card:\n{}\n\nThe ledger is ~/.findings/{}/ledger.jsonl and the search code is the findings repo (run.py, hunt/).\n",
        d.card, d.name
    ));
    ctx
}
