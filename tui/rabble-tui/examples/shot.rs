//! `cargo run --release --offline -p rabble-tui --example shot -- FRAMES.jsonl COLSxROWS`: replay recorded
//! engine frames into the real `App`, draw one frame into ratatui's in-memory TestBackend (no terminal, no
//! window) and print every cell as JSON lines `{"x","y","ch","fg","bg"}` (colours as [r,g,b], null = terminal
//! default). `shots/render.py` turns that into a PNG for the READMEs. Units: columns and rows of terminal cells.
use rabble_proto::Frame;
use rabble_tui::app::{App, Config, Start};
use rabble_tui::client::Handle;
use rabble_tui::prefs::Settings;
use rabble_tui::theme::Theme;
use ratatui::backend::TestBackend;
use ratatui::style::Color;
use ratatui::Terminal;

/// A ratatui colour as `[r,g,b]` JSON, or `null` for the terminal's own default.
fn rgb(c: Color) -> String {
    match c {
        Color::Rgb(r, g, b) => format!("[{r},{g},{b}]"),
        _ => "null".to_owned(),
    }
}

fn main() -> std::io::Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let file = args.first().expect("FRAMES.jsonl");
    let (w, h): (u16, u16) = args
        .get(1)
        .and_then(|s| s.split_once('x'))
        .map(|(a, b)| (a.parse().expect("cols"), b.parse().expect("rows")))
        .unwrap_or((110, 34));
    let (handle, _rx) = Handle::detached();
    let cfg = Config { cwd: "~/RaBbLE-Collective".into(), start: Start::New { resume: None }, client: "shot".into() };
    let mut app = App::new(cfg, Theme::from_env(), Settings::default(), handle);
    app.session = Some("s".into());
    for line in std::fs::read_to_string(file)?.lines().filter(|l| !l.trim().is_empty()) {
        let mut frame = Frame::parse(line).map_err(std::io::Error::other)?;
        frame.session = Some("s".into());
        app.on_frame(frame);
    }
    // The run loop draws, ticks the face between inputs, then draws again: a face only ticks once a draw has
    // put it on screen. So draw once to place it, tick it, and draw the frame we keep. FACE_TICKS frames at
    // FACE_STEP apart is about one second of the face's own clock.
    const FACE_TICKS: u32 = 12;
    const FACE_STEP: std::time::Duration = std::time::Duration::from_millis(90);
    let mut term = Terminal::new(TestBackend::new(w, h))?;
    term.draw(|f| app.draw(f))?;
    let start = std::time::Instant::now();
    for tick in 1..=FACE_TICKS {
        app.tick_face(start + FACE_STEP * tick);
    }
    term.draw(|f| app.draw(f))?;
    let buf = term.backend().buffer();
    for y in 0..h {
        for x in 0..w {
            let cell = &buf[(x, y)];
            println!(
                "{{\"x\":{x},\"y\":{y},\"ch\":{},\"fg\":{},\"bg\":{}}}",
                serde_json::to_string(cell.symbol()).unwrap(),
                rgb(cell.fg),
                rgb(cell.bg)
            );
        }
    }
    Ok(())
}
