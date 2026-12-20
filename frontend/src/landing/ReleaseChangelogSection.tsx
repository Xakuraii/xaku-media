import React from "react";
import { Tag, Check, ExternalLink } from "lucide-react";
import { RELEASE_CONFIG } from "./downloadConfig";

export const ReleaseChangelogSection: React.FC = () => {
  const highlights = [
    "Universal Web & Adult-Site Scanning: scan any public video site, multi-page image gallery, or HTML5/HLS webpage via GenericWebProvider and ~1,750+ dedicated yt-dlp extractors — automatically organized under Others/ while keeping Facebook, Instagram, TikTok, X & YouTube separate",
    "Direct Progressive MP4 Previews: preserves direct HTTPS MP4 streams when codec metadata is omitted (fixing Pornhub and similar adult/generic video previews) with Range streaming through the secure Electron preview proxy",
    "Album Subfolder Prompt & Persistent Routing: when scanning albums, playlists, carousels, or web galleries across all 5 main platforms and Others, choose Direct vs Album subfolder with its own Images/Videos and xakumedia-library.json — remembered across rescans and portable backups",
    "Download Library Shift+Click Multi-Select & Live Rescan Sync: Scan-Media-style Shift+Click range selection, batch delete updating xakumedia-library.json by identity and filename, automatic download_tasks + settled cache purging so deleted files immediately return as New, and formatted Markdown release notes in the Update popup",
    "Built on Smart Collections local Rust + FFmpeg deduplication, NTFS hard links, nested collection folders, Chrome TLS impersonation, and cross-device JSON backup & restore",
  ];

  return (
    <section id="changelog" className="border-t border-hairline bg-band transition-colors duration-300">
      <div className="lc-container py-16 sm:py-24">
        <div className="max-w-xl">
          <h2 className="section-title">Release notes</h2>
          <p className="section-lead">
            Latest v2.4.0 Universal Web Scanning, Album Subfolders, Library Multi-Select &amp; Progressive MP4 Previews release.
          </p>
        </div>

        {/* Release document */}
        <div className="mt-10 sm:mt-14 max-w-4xl rounded-2xl border border-hairline bg-page overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-3 px-6 sm:px-8 py-5 border-b border-hairline bg-band">
            <div className="flex items-center gap-3.5">
              <span className="grid place-items-center w-9 h-9 rounded-lg bg-brand-red/10 text-accent">
                <Tag className="w-[18px] h-[18px]" aria-hidden="true" />
              </span>
              <div>
                <div className="flex items-center gap-2.5">
                  <h3 className="font-display text-base font-semibold text-ink">
                    XakuMedia {RELEASE_CONFIG.latestTag}
                  </h3>
                  <span className="rounded-full bg-brand-red/10 text-accent px-2.5 py-0.5 font-mono text-[10px] font-medium">
                    Universal Web &amp; Albums
                  </span>
                </div>
                <p className="mt-1 font-mono text-xs text-faint">
                  Released {RELEASE_CONFIG.releaseDate} · Windows 64-bit
                </p>
              </div>
            </div>

            <a
              href={RELEASE_CONFIG.releasesUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg border border-hairline bg-page text-xs font-medium text-muted hover:text-ink transition-colors duration-150"
            >
              <span>GitHub Releases</span>
              <ExternalLink className="w-3.5 h-3.5" />
            </a>
          </div>

          <ul className="px-6 sm:px-8 py-6 space-y-3.5">
            {highlights.map((item) => (
              <li key={item} className="flex items-start gap-3 text-sm text-muted">
                <Check className="w-4 h-4 text-accent shrink-0 mt-0.5" aria-hidden="true" />
                <span className="leading-relaxed">{item}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
};
