import React from "react";
import { parseInlineMarkdown, parseMarkdownBlocks } from "../desktop/markdownUtils";

interface ReleaseNotesMarkdownProps {
  notes: string;
  onOpenLink?: (url: string) => void;
}

function renderInline(text: string, onOpenLink?: (url: string) => void): React.ReactNode[] {
  return parseInlineMarkdown(text).map((tok, idx) => {
    switch (tok.type) {
      case "bold":
        return (
          <strong key={idx} className="font-semibold text-ink">
            {tok.value}
          </strong>
        );
      case "italic":
        return (
          <em key={idx} className="italic text-ink/90">
            {tok.value}
          </em>
        );
      case "code":
        return (
          <code
            key={idx}
            className="rounded border border-hairline bg-raised px-1 py-0.5 font-mono text-[10.5px] text-ink"
          >
            {tok.value}
          </code>
        );
      case "link":
        return (
          <a
            key={idx}
            href={tok.href}
            target="_blank"
            rel="noopener noreferrer"
            onClick={(e) => {
              if (onOpenLink) {
                e.preventDefault();
                onOpenLink(tok.href);
              }
            }}
            className="font-medium text-accent underline underline-offset-2 hover:text-accent-vivid"
          >
            {tok.label}
          </a>
        );
      default:
        return <React.Fragment key={idx}>{tok.value}</React.Fragment>;
    }
  });
}

export function ReleaseNotesMarkdown({ notes, onOpenLink }: ReleaseNotesMarkdownProps) {
  const blocks = parseMarkdownBlocks(notes);

  return (
    <div className="max-h-72 space-y-2.5 overflow-y-auto rounded-xl border border-hairline bg-surface p-3.5 text-xs leading-relaxed text-muted">
      {blocks.map((block, idx) => {
        if (block.type === "hr") {
          return <hr key={idx} className="border-hairline" />;
        }
        if (block.type === "heading") {
          const sizeClass =
            block.level === 1
              ? "text-sm font-bold text-ink"
              : block.level === 2
                ? "text-[13px] font-bold text-ink pt-1"
                : "text-xs font-semibold text-ink pt-0.5";
          return (
            <h4 key={idx} className={sizeClass}>
              {renderInline(block.text, onOpenLink)}
            </h4>
          );
        }
        if (block.type === "ul") {
          return (
            <ul key={idx} className="list-disc space-y-1 pl-4 text-ink/85">
              {block.items.map((item, itemIdx) => (
                <li key={itemIdx}>{renderInline(item, onOpenLink)}</li>
              ))}
            </ul>
          );
        }
        if (block.type === "ol") {
          return (
            <ol key={idx} className="list-decimal space-y-1 pl-4 text-ink/85">
              {block.items.map((item, itemIdx) => (
                <li key={itemIdx}>{renderInline(item, onOpenLink)}</li>
              ))}
            </ol>
          );
        }
        return (
          <p key={idx} className="text-ink/85">
            {renderInline(block.text, onOpenLink)}
          </p>
        );
      })}
    </div>
  );
}
