use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, ToSocketAddrs};

use ipnet::{Ipv4Net, Ipv6Net};
use url::Url;

pub const MAX_URL_LENGTH: usize = 2048;

const BLOCKED_HOSTNAMES: &[&str] = &[
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata",
];

fn is_public_ipv4(ip: Ipv4Addr) -> bool {
    if ip.is_loopback()
        || ip.is_private()
        || ip.is_link_local()
        || ip.is_multicast()
        || ip.is_broadcast()
        || ip.is_unspecified()
        || ip.is_documentation()
    {
        return false;
    }
    let blocked_cidrs: &[&str] = &[
        "0.0.0.0/8",
        "100.64.0.0/10",   // CGNAT RFC 6598
        "192.0.0.0/24",    // IETF protocol assignments
        "198.18.0.0/15",   // Benchmarking
        "240.0.0.0/4",     // Reserved
    ];
    for cidr in blocked_cidrs {
        if let Ok(net) = cidr.parse::<Ipv4Net>() {
            if net.contains(&ip) {
                return false;
            }
        }
    }
    true
}

fn is_public_ipv6(ip: Ipv6Addr) -> bool {
    if let Some(mapped) = ip.to_ipv4_mapped() {
        return is_public_ipv4(mapped);
    }
    if ip.is_loopback() || ip.is_unspecified() || ip.is_multicast() {
        return false;
    }
    let blocked_cidrs: &[&str] = &[
        "fc00::/7",      // Unique local addresses
        "fe80::/10",     // Link-local
        "fec0::/10",     // Deprecated site-local
        "2001:db8::/32", // Documentation
        "::ffff:0:0/96", // IPv4-mapped prefix guard
    ];
    for cidr in blocked_cidrs {
        if let Ok(net) = cidr.parse::<Ipv6Net>() {
            if net.contains(&ip) {
                return false;
            }
        }
    }
    true
}

pub fn is_public_ip(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => is_public_ipv4(v4),
        IpAddr::V6(v6) => is_public_ipv6(v6),
    }
}

pub fn validate_with_resolver<F>(raw: &str, resolver: F) -> Result<Url, String>
where
    F: Fn(&str, u16) -> Result<Vec<IpAddr>, String>,
{
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err("URL must not be empty.".to_string());
    }
    if trimmed.len() > MAX_URL_LENGTH {
        return Err(format!("URL exceeds maximum length ({MAX_URL_LENGTH})."));
    }
    if trimmed.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return Err("URL must not contain whitespace or control characters.".to_string());
    }

    let parsed = Url::parse(trimmed).map_err(|_| "Malformed media URL.".to_string())?;
    let scheme = parsed.scheme().to_ascii_lowercase();
    if scheme != "http" && scheme != "https" {
        return Err("Only http:// and https:// URLs are permitted.".to_string());
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err("Credentials embedded in URLs are prohibited.".to_string());
    }

    let host = parsed
        .host_str()
        .ok_or_else(|| "URL must contain a valid hostname.".to_string())?
        .trim_end_matches('.')
        .to_ascii_lowercase();

    if host.is_empty() || host.starts_with('-') {
        return Err("Invalid URL hostname.".to_string());
    }
    if BLOCKED_HOSTNAMES.contains(&host.as_str())
        || host.ends_with(".localhost")
        || host.ends_with(".local")
        || host.ends_with(".internal")
    {
        return Err("Local and internal hostnames are blocked by SSRF policy.".to_string());
    }

    // Reject raw decimal/hex integer IP obfuscation (e.g. 2130706433, 0x7f000001)
    if host.parse::<u128>().is_ok()
        || (host.starts_with("0x") && u128::from_str_radix(&host[2..], 16).is_ok())
    {
        return Err("Numeric/obfuscated IP hostnames are blocked.".to_string());
    }

    // Check literal IPv4 / IPv6
    let stripped = host.trim_start_matches('[').trim_end_matches(']');
    if let Ok(literal_ip) = stripped.parse::<IpAddr>() {
        if !is_public_ip(literal_ip) {
            return Err("Non-public IP address blocked by SSRF policy.".to_string());
        }
        return Ok(parsed);
    }

    // Resolve DNS and verify EVERY resolved address is globally routable public
    let port = parsed.port_or_known_default().unwrap_or(443);
    let ips = resolver(&host, port)?;
    if ips.is_empty() {
        return Err("Hostname resolved to no addresses.".to_string());
    }
    for ip in ips {
        if !is_public_ip(ip) {
            return Err("Hostname resolved to a non-public IP blocked by SSRF policy.".to_string());
        }
    }

    Ok(parsed)
}

pub fn validate_public_media_url(raw: &str) -> Result<Url, String> {
    validate_with_resolver(raw, |host, port| {
        (host, port)
            .to_socket_addrs()
            .map(|iter| iter.map(|sa| sa.ip()).collect::<Vec<_>>())
            .map_err(|_| "Could not resolve media hostname.".to_string())
    })
}
