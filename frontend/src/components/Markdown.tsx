import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

/** Only these link targets are kept; everything else (javascript:, data:, relative paths into
 * DIGARTA, …) becomes plain text. */
const SAFE_URL = /^(https?:\/\/|mailto:)/i;

export function safeUrl(url: string | null | undefined): string | null {
  const value = (url ?? "").trim();
  return SAFE_URL.test(value) ? value : null;
}

function ExternalLink({ href, children }: { href: string | undefined; children: ReactNode }) {
  const target = safeUrl(href);
  if (!target) return <span>{children}</span>;
  return (
    <a
      href={target}
      target="_blank"
      rel="noopener noreferrer nofollow"
      className="text-blue-900 underline break-words"
    >
      {children}
    </a>
  );
}

/** Images are never loaded (no tracking pixels, no requests on the user's behalf): an image
 * becomes a link labelled with its alt text. */
function ImagePlaceholder({ src, alt }: { src: string | undefined; alt: string | undefined }) {
  const { t } = useTranslation();
  const label = t("markdown.image", { alt: alt?.trim() || t("markdown.noAlt") });
  return <ExternalLink href={src}>{label}</ExternalLink>;
}

const COMPONENTS: Components = {
  a: ({ href, children }) => <ExternalLink href={href}>{children}</ExternalLink>,
  img: ({ src, alt }) => (
    <ImagePlaceholder src={typeof src === "string" ? src : undefined} alt={alt} />
  ),
  h1: ({ children }) => <h3 className="text-base font-semibold">{children}</h3>,
  h2: ({ children }) => <h3 className="text-base font-semibold">{children}</h3>,
  h3: ({ children }) => <h4 className="font-semibold">{children}</h4>,
  h4: ({ children }) => <h4 className="font-semibold">{children}</h4>,
  h5: ({ children }) => <h4 className="font-semibold">{children}</h4>,
  h6: ({ children }) => <h4 className="font-semibold">{children}</h4>,
  p: ({ children }) => <p className="break-words">{children}</p>,
  ul: ({ children, className }) => (
    <ul className={className?.includes("contains-task-list") ? "space-y-1" : "list-disc pl-5"}>
      {children}
    </ul>
  ),
  ol: ({ children }) => <ol className="list-decimal pl-5">{children}</ol>,
  blockquote: ({ children }) => (
    <blockquote className="border-l-4 border-slate-300 pl-3 text-slate-700">{children}</blockquote>
  ),
  code: ({ children }) => (
    <code className="rounded bg-slate-100 px-1 font-mono text-[0.9em]">{children}</code>
  ),
  pre: ({ children }) => (
    <pre className="overflow-x-auto rounded bg-slate-100 p-2 font-mono text-xs">{children}</pre>
  ),
  table: ({ children }) => (
    <div className="overflow-x-auto">
      <table className="text-left text-sm">{children}</table>
    </div>
  ),
  th: ({ children }) => (
    <th className="border border-slate-200 px-2 py-1 font-medium">{children}</th>
  ),
  td: ({ children }) => <td className="border border-slate-200 px-2 py-1">{children}</td>,
  input: ({ checked }) => (
    <input type="checkbox" checked={checked ?? false} disabled readOnly className="mr-1" />
  ),
};

/** Markdown from Paperless-ngx notes (untrusted). No raw HTML, safe links only, no images.
 * The one place notes are rendered (0.6.5, ADR-0017). */
export function Markdown({ text }: { text: string }) {
  return (
    <div className="space-y-2 text-sm text-slate-900">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        skipHtml
        urlTransform={(url) => safeUrl(url) ?? ""}
        components={COMPONENTS}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
