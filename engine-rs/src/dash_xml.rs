use quick_xml::events::Event as XmlEvent;
use quick_xml::Reader;

#[derive(Debug, Clone)]
pub struct DashFormat {
    pub format_id: String,
    pub container: String,
    pub resolution: Option<String>,
    pub video_codec: Option<String>,
    pub audio_codec: Option<String>,
    pub width: Option<u32>,
    pub height: Option<u32>,
    pub url: String,
    pub requires_merge: bool,
    pub format_note: Option<String>,
}

fn normalize_codec(raw: &str) -> Option<String> {
    if raw.is_empty() {
        return None;
    }
    let lower = raw.to_ascii_lowercase();
    const ALIASES: [(&str, &str); 14] = [
        ("avc1", "h264"),
        ("h264", "h264"),
        ("vp09", "vp9"),
        ("vp9", "vp9"),
        ("vp08", "vp8"),
        ("vp8", "vp8"),
        ("av01", "av1"),
        ("av1", "av1"),
        ("hev1", "hevc"),
        ("hvc1", "hevc"),
        ("hevc", "hevc"),
        ("mp4a", "aac"),
        ("aac", "aac"),
        ("opus", "opus"),
    ];
    for (prefix, canon) in ALIASES {
        if lower.contains(prefix) {
            return Some(canon.to_string());
        }
    }
    Some(lower)
}

fn codec_preference_rank(codec: &str) -> u32 {
    match codec.to_ascii_lowercase().as_str() {
        "h264" => 3,
        "vp9" => 2,
        "av1" => 1,
        _ => 0,
    }
}

fn parse_iso_duration(val: &str) -> Option<f64> {
    let trimmed = val.trim().to_ascii_uppercase();
    let rest = trimmed.strip_prefix("PT")?;
    if rest.is_empty() {
        return None;
    }
    let mut num_buf = String::new();
    let mut total = 0.0_f64;
    let mut matched = false;
    for ch in rest.chars() {
        if ch.is_ascii_digit() || ch == '.' {
            num_buf.push(ch);
        } else {
            let v: f64 = num_buf.parse().ok()?;
            num_buf.clear();
            match ch {
                'H' => {
                    total += v * 3600.0;
                    matched = true;
                }
                'M' => {
                    total += v * 60.0;
                    matched = true;
                }
                'S' => {
                    total += v;
                    matched = true;
                }
                _ => return None,
            }
        }
    }
    if matched && num_buf.is_empty() && total > 0.0 {
        Some(total)
    } else {
        None
    }
}

fn local_name(bytes: &[u8]) -> &[u8] {
    match bytes.iter().rposition(|&b| b == b':') {
        Some(idx) => &bytes[idx + 1..],
        None => bytes,
    }
}

#[derive(Default)]
struct AdaptationContext {
    is_audio: bool,
    is_video: bool,
    mime_base: String,
}

#[derive(Default)]
struct RepContext {
    active: bool,
    mime: String,
    codecs: String,
    bandwidth: u64,
    width: Option<u32>,
    height: Option<u32>,
    fb_quality: Option<String>,
    base_url: Option<String>,
}

pub fn parse_dash_mpd(xml: &str) -> (Vec<DashFormat>, Option<f64>) {
    if xml.is_empty() || !xml.contains("<MPD") {
        return (Vec::new(), None);
    }

    let mut reader = Reader::from_str(xml);
    reader.config_mut().trim_text(true);

    let mut duration_seconds: Option<f64> = None;
    let mut adapt = AdaptationContext::default();
    let mut in_adapt = false;
    let mut rep = RepContext::default();
    let mut in_base_url = false;

    let mut video_formats: Vec<((u32, u32, u32, u64), DashFormat)> = Vec::new();
    let mut audio_formats: Vec<(u64, DashFormat)> = Vec::new();

    loop {
        match reader.read_event() {
            Ok(XmlEvent::Start(ref e)) | Ok(XmlEvent::Empty(ref e)) => {
                let qname = e.name();
                let lname = local_name(qname.as_ref());
                if lname == b"MPD" {
                    for attr in e.attributes().flatten() {
                        if attr.key.as_ref() == b"mediaPresentationDuration" {
                            if let Ok(v) = attr.unescape_value() {
                                duration_seconds = parse_iso_duration(v.as_ref());
                            }
                        }
                    }
                } else if lname == b"AdaptationSet" {
                    in_adapt = true;
                    adapt = AdaptationContext::default();
                    for attr in e.attributes().flatten() {
                        let key = attr.key.as_ref();
                        if key == b"contentType" {
                            if let Ok(v) = attr.unescape_value() {
                                let l = v.to_ascii_lowercase();
                                if l == "audio" {
                                    adapt.is_audio = true;
                                } else if l == "video" {
                                    adapt.is_video = true;
                                }
                            }
                        } else if key == b"mimeType" {
                            if let Ok(v) = attr.unescape_value() {
                                adapt.mime_base = v.to_ascii_lowercase();
                                if adapt.mime_base.starts_with("audio/") {
                                    adapt.is_audio = true;
                                } else if adapt.mime_base.starts_with("video/") {
                                    adapt.is_video = true;
                                }
                            }
                        }
                    }
                } else if lname == b"Representation" && in_adapt {
                    rep = RepContext {
                        active: true,
                        mime: adapt.mime_base.clone(),
                        ..Default::default()
                    };
                    for attr in e.attributes().flatten() {
                        let key = attr.key.as_ref();
                        let Ok(val) = attr.unescape_value() else {
                            continue;
                        };
                        let s = val.as_ref();
                        match key {
                            b"mimeType" => rep.mime = s.to_ascii_lowercase(),
                            b"codecs" => rep.codecs = s.to_string(),
                            b"bandwidth" => rep.bandwidth = s.parse().unwrap_or(0),
                            b"width" => rep.width = s.parse().ok(),
                            b"height" => rep.height = s.parse().ok(),
                            b"FBQualityLabel" => {
                                if !s.is_empty() {
                                    rep.fb_quality = Some(s.to_string());
                                }
                            }
                            _ => {}
                        }
                    }
                } else if lname == b"BaseURL" && rep.active {
                    in_base_url = true;
                }
            }
            Ok(XmlEvent::Text(e)) => {
                if in_base_url && rep.active && rep.base_url.is_none() {
                    if let Ok(txt) = e.unescape() {
                        let trimmed = txt.trim();
                        if !trimmed.is_empty() {
                            rep.base_url = Some(trimmed.to_string());
                        }
                    }
                }
            }
            Ok(XmlEvent::End(ref e)) => {
                let qname = e.name();
                let lname = local_name(qname.as_ref());
                if lname == b"BaseURL" {
                    in_base_url = false;
                } else if lname == b"Representation" && rep.active {
                    if let Some(base_url) = rep.base_url.take() {
                        let codec = normalize_codec(&rep.codecs);
                        if adapt.is_audio || rep.mime.starts_with("audio/") {
                            let fid = if audio_formats.is_empty() {
                                "audio".to_string()
                            } else {
                                format!("audio-{}", audio_formats.len() + 1)
                            };
                            audio_formats.push((
                                rep.bandwidth,
                                DashFormat {
                                    format_id: fid,
                                    container: "m4a".into(),
                                    resolution: None,
                                    video_codec: None,
                                    audio_codec: Some(codec.unwrap_or_else(|| "aac".into())),
                                    width: None,
                                    height: None,
                                    url: base_url,
                                    requires_merge: false,
                                    format_note: Some("audio".into()),
                                },
                            ));
                        } else if adapt.is_video || rep.mime.starts_with("video/") {
                            let short_edge = match (rep.width, rep.height) {
                                (Some(w), Some(h)) if w > 0 && h > 0 => Some(w.min(h)),
                                (_, Some(h)) => Some(h),
                                _ => None,
                            };
                            let quality_label = rep.fb_quality.clone().unwrap_or_else(|| {
                                short_edge
                                    .map(|se| format!("{se}p"))
                                    .unwrap_or_else(|| "original".into())
                            });
                            let v_codec = codec.unwrap_or_else(|| "h264".into());
                            let fid = if quality_label.is_empty() {
                                v_codec.clone()
                            } else {
                                format!("{quality_label}-{v_codec}")
                            };
                            let resolution = match (rep.width, rep.height) {
                                (Some(w), Some(h)) if w > 0 && h > 0 => Some(format!("{w}x{h}")),
                                _ => None,
                            };
                            let rank = (
                                rep.height.unwrap_or(0),
                                rep.width.unwrap_or(0),
                                codec_preference_rank(&v_codec),
                                rep.bandwidth,
                            );
                            video_formats.push((
                                rank,
                                DashFormat {
                                    format_id: fid,
                                    container: "mp4".into(),
                                    resolution,
                                    video_codec: Some(v_codec.clone()),
                                    audio_codec: None,
                                    width: rep.width,
                                    height: rep.height,
                                    url: base_url,
                                    requires_merge: false,
                                    format_note: Some(format!("DASH {quality_label} ({v_codec})")),
                                },
                            ));
                        }
                    }
                    rep = RepContext::default();
                } else if lname == b"AdaptationSet" {
                    in_adapt = false;
                }
            }
            Ok(XmlEvent::Eof) => break,
            Err(_) => return (Vec::new(), None),
            _ => {}
        }
    }

    video_formats.sort_by(|a, b| b.0.cmp(&a.0));
    audio_formats.sort_by(|a, b| b.0.cmp(&a.0));

    let has_audio = !audio_formats.is_empty();
    let mut ordered = Vec::with_capacity(video_formats.len() + usize::from(has_audio));
    let mut seen_ids = std::collections::HashSet::new();

    for (_, mut fmt) in video_formats {
        fmt.requires_merge = has_audio;
        if seen_ids.contains(&fmt.format_id) {
            fmt.format_id = format!("{}-{}", fmt.format_id, seen_ids.len() + 1);
        }
        seen_ids.insert(fmt.format_id.clone());
        ordered.push(fmt);
    }

    if let Some((_, mut best_audio)) = audio_formats.into_iter().next() {
        best_audio.format_id = "audio".into();
        ordered.push(best_audio);
    }

    (ordered, duration_seconds)
}
