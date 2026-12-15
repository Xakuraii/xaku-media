import React from "react";
import {
  Search,
  Sparkles,
  Film,
  Cpu,
  FolderSync,
  Cookie,
} from "lucide-react";

export const FeaturesSection: React.FC = () => {
  const features = [
    {
      icon: Search,
      title: "5-platform bulk media discovery",
      description:
        "Scans profiles, Reels, 24h Stories, Highlights, Shorts, and albums across Facebook, TikTok, Instagram, X, and YouTube with live stage progress and full Unicode support.",
    },
    {
      icon: Sparkles,
      title: "Smart Collections duplicate finder",
      description:
        "Combine creator folders across platforms with Rust BLAKE3 exact hashes, perceptual PDQ/SSIM image matching, FFmpeg video fingerprinting, and NTFS hard-link storage recovery.",
    },
    {
      icon: Cpu,
      title: "Hybrid Rust + Python engine",
      description:
        "Native PyO3 segmented 4-part Range transfers, parallel video+audio downloads, HEVC local preview fallback, and fast stall recovery backed by local SQLite WAL.",
    },
    {
      icon: Film,
      title: "Quality-aware FFmpeg muxing",
      description:
        "Matches your target resolution by short edge (1080p/4K), excludes skipped items automatically, and muxes video + audio losslessly without unnecessary re-encoding.",
    },
    {
      icon: FolderSync,
      title: "Nested collections & Portable Backup",
      description:
        "Group creators into nested collection folders, sort Download Library by date or name, and export SQLite + Smart Collections manifests to JSON for seamless PC transfers.",
    },
    {
      icon: Cookie,
      title: "Multi-account cookie failover",
      description:
        "Import multiple Netscape .txt cookie files at once; ranks accessible accounts first and fails over across saved sessions with Chrome BoringSSL impersonation.",
    },
  ];

  return (
    <section id="features" className="border-t border-hairline bg-band transition-colors duration-300">
      <div className="lc-container py-14 sm:py-20">
        {/* Section heading */}
        <div className="max-w-xl">
          <h2 className="section-title">
            Built for bulk discovery, tuned for control
          </h2>
          <p className="section-lead">
            Scan, filter, skip, and organize media locally on Windows.
          </p>
        </div>

        {/* Spec-sheet grid: hairline dividers instead of stacked cards */}
        <div className="mt-10 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-px rounded-2xl border border-hairline bg-hairline overflow-hidden">
          {features.map((feat) => {
            const Icon = feat.icon;
            return (
              <div
                key={feat.title}
                className="bg-page p-6 transition-colors duration-150 hover:bg-raised"
              >
                <div className="grid place-items-center w-10 h-10 rounded-lg border border-hairline bg-band text-accent">
                  <Icon className="w-5 h-5" />
                </div>
                <h3 className="mt-4 font-display text-base font-semibold text-ink">
                  {feat.title}
                </h3>
                <p className="mt-1.5 text-sm text-muted leading-relaxed">
                  {feat.description}
                </p>
              </div>
            );
          })}
        </div>
      </div>
    </section>
  );
};
