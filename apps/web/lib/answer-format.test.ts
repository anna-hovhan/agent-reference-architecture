import assert from "node:assert/strict";
import { test } from "node:test";

import { parseAnswer, parseInline } from "./answer-format.ts";

test("bold, italic and code become marks; citations stay text", () => {
  assert.deepEqual(
    parseInline("**Order:** see `get_order` and *this* [refunds-standard#0]."),
    [
      { kind: "strong", children: [{ kind: "text", text: "Order:" }] },
      { kind: "text", text: " see " },
      { kind: "code", text: "get_order" },
      { kind: "text", text: " and " },
      { kind: "em", children: [{ kind: "text", text: "this" }] },
      { kind: "text", text: " [refunds-standard#0]." },
    ],
  );
});

test("unclosed or spaced marks and underscores stay literal", () => {
  assert.deepEqual(parseInline("2 * 3 = 6, **open, issue_refund_ok"), [
    { kind: "text", text: "2 * 3 = 6, **open, issue_refund_ok" },
  ]);
});

test("markup is never interpreted: angle brackets stay text", () => {
  assert.deepEqual(parseInline("<img src=x onerror=alert(1)> **<b>**"), [
    { kind: "text", text: "<img src=x onerror=alert(1)> " },
    { kind: "strong", children: [{ kind: "text", text: "<b>" }] },
  ]);
});

test("a live answer: a paragraph, then a bullet list without a blank line before it", () => {
  const blocks = parseAnswer(
    "I can't confirm that this refund is allowed.\n- **Order:** ORD-100232 is a tent.\n- **Policy:** none covers lateness\n  for this order.",
  );
  assert.equal(blocks.length, 2);
  assert.equal(blocks[0].kind, "paragraph");
  assert.deepEqual(blocks[1], {
    kind: "list",
    ordered: false,
    items: [
      [
        { kind: "strong", children: [{ kind: "text", text: "Order:" }] },
        { kind: "text", text: " ORD-100232 is a tent." },
      ],
      [
        { kind: "strong", children: [{ kind: "text", text: "Policy:" }] },
        { kind: "text", text: " none covers lateness for this order." },
      ],
    ],
  });
});

test("headings, numbered lists and paragraphs split on blank lines", () => {
  const blocks = parseAnswer(
    "## Summary\n\nFirst line\nsecond line\n\n1. one\n2) two",
  );
  assert.deepEqual(
    blocks.map((b) => b.kind),
    ["heading", "paragraph", "list"],
  );
  assert.equal(blocks[1].kind === "paragraph" && blocks[1].lines.length, 2);
  assert.equal(blocks[2].kind === "list" && blocks[2].ordered, true);
});

test("plain text answers come back as one paragraph", () => {
  assert.deepEqual(
    parseAnswer("Refunds take 5 business days [refunds-standard#0]."),
    [
      {
        kind: "paragraph",
        lines: [
          [
            {
              kind: "text",
              text: "Refunds take 5 business days [refunds-standard#0].",
            },
          ],
        ],
      },
    ],
  );
});
