use std::net::{IpAddr, Ipv4Addr};
use std::time::Duration;

use reqwest::redirect::Policy;
use reqwest::Client;
use url::Url;

pub fn is_ip_private_or_local(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => is_v4_private_or_local(v4),
        IpAddr::V6(v6) => {
            if let Some(mapped) = v6.to_ipv4_mapped() {
                return is_v4_private_or_local(mapped);
            }
            v6.is_loopback()
                || v6.is_unspecified()
                || v6.is_multicast()
                || (v6.segments()[0] & 0xfe00) == 0xfc00
                || (v6.segments()[0] & 0xffc0) == 0xfe80
        }
    }
}

pub fn is_v4_private_or_local(v4: Ipv4Addr) -> bool {
    let oct = v4.octets();
    v4.is_private()
        || v4.is_loopback()
        || v4.is_link_local()
        || v4.is_broadcast()
        || v4.is_multicast()
        || v4.is_unspecified()
        || (oct[0] == 100 && (oct[1] & 0xc0) == 64)
}

pub fn is_blocked_url(url_str: &str, allow_private: bool) -> Result<(Url, String), String> {
    let parsed = Url::parse(url_str.trim()).map_err(|e| format!("Malformed URL: {e}"))?;
    let scheme = parsed.scheme().to_ascii_lowercase();
    if scheme != "http" && scheme != "https" {
        return Err(format!("Unsupported URL scheme '{scheme}'."));
    }
    let host = parsed
        .host_str()
        .ok_or_else(|| "URL is missing hostname.".to_string())?
        .to_ascii_lowercase();

    if !allow_private {
        const BLOCKED_HOSTS: [&str; 8] = [
            "localhost",
            "localhost.localdomain",
            "ip6-localhost",
            "ip6-loopback",
            "instance-data",
            "metadata",
            "metadata.google.internal",
            "metadata.internal",
        ];
        const BLOCKED_SUFFIXES: [&str; 6] = [
            ".localhost",
            ".local",
            ".internal",
            ".localdomain",
            ".lan",
            ".home.arpa",
        ];
        if BLOCKED_HOSTS.contains(&host.as_str())
            || BLOCKED_SUFFIXES.iter().any(|s| host.ends_with(s))
        {
            return Err(format!("Blocked local hostname '{host}'."));
        }
        let host_clean = host.trim_start_matches('[').trim_end_matches(']');
        if let Ok(ip) = host_clean.parse::<IpAddr>() {
            if is_ip_private_or_local(ip) {
                return Err(format!("Access to private/local IP '{ip}' is blocked."));
            }
        }
    }
    Ok((parsed, host))
}

pub fn build_http_client(allow_private: bool) -> Client {
    let policy = Policy::custom(move |attempt| {
        if attempt.previous().len() >= 8 {
            return attempt.error("Too many redirects");
        }
        let target = attempt.url().as_str();
        if let Err(msg) = is_blocked_url(target, allow_private) {
            return attempt.error(msg);
        }
        attempt.follow()
    });
    Client::builder()
        .pool_max_idle_per_host(64)
        .pool_idle_timeout(Duration::from_secs(30))
        .tcp_nodelay(true)
        .tcp_keepalive(Duration::from_secs(20))
        .connect_timeout(Duration::from_secs(10))
        .redirect(policy)
        .build()
        .expect("Failed to construct reqwest Client")
}
