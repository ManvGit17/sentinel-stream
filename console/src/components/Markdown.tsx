import ReactMarkdown from "react-markdown";

/** Only web links stay links; anything else (javascript:, data:, relative) loses its target. */
function webOnly(url: string): string {
  return /^https?:\/\//i.test(url) ? url : "";
}

/** Attacker-written text can reach reports and answers: raw HTML is never rendered. */
export function Markdown({ text }: { text: string }) {
  return (
    <div className="markdown">
      <ReactMarkdown
        urlTransform={webOnly}
        disallowedElements={["img"]}
        components={{
          a: ({ href, children }) =>
            href ? (
              <a href={href} target="_blank" rel="noopener noreferrer">
                {children}
              </a>
            ) : (
              <span>{children}</span>
            ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
