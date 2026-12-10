import { Fragment, type ReactNode } from "react";

import { parseAnswer, type Inline } from "@/lib/answer-format";

/** An answer with its Markdown formatting shown, built from React elements only (no HTML). */
export function AnswerText({ text }: { text: string }) {
  return (
    <div className="space-y-3" data-testid="answer">
      {parseAnswer(text).map((block, i) => {
        if (block.kind === "heading") {
          return (
            <p key={i} className="font-semibold">
              {inline(block.content)}
            </p>
          );
        }
        if (block.kind === "code") {
          return (
            <pre key={i} className="overflow-x-auto rounded bg-slate-100 p-3 text-xs">
              <code>{block.text}</code>
            </pre>
          );
        }
        if (block.kind === "list") {
          const List = block.ordered ? "ol" : "ul";
          return (
            <List
              key={i}
              start={block.ordered && block.start !== 1 ? block.start : undefined}
              className={`space-y-1 pl-5 ${block.ordered ? "list-decimal" : "list-disc"}`}
            >
              {block.items.map((item, j) => (
                <li key={j}>{inline(item)}</li>
              ))}
            </List>
          );
        }
        return (
          <p key={i} className="whitespace-pre-wrap">
            {block.lines.map((line, j) => (
              <Fragment key={j}>
                {j ? <br /> : null}
                {inline(line)}
              </Fragment>
            ))}
          </p>
        );
      })}
    </div>
  );
}

function inline(nodes: Inline[]): ReactNode {
  return nodes.map((node, i) => {
    switch (node.kind) {
      case "strong":
        return <strong key={i}>{inline(node.children)}</strong>;
      case "em":
        return <em key={i}>{inline(node.children)}</em>;
      case "code":
        return (
          <code key={i} className="rounded bg-slate-100 px-1 text-[0.9em]">
            {node.text}
          </code>
        );
      default:
        return <Fragment key={i}>{node.text}</Fragment>;
    }
  });
}
