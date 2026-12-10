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
    start: 1,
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

test("a numbered list spaced out with blank lines stays one list", () => {
  const blocks = parseAnswer("Steps:\n\n1. Look up the order.\n\n2. Check the policy.\n\nDone.");
  assert.deepEqual(
    blocks.map((b) => b.kind),
    ["paragraph", "list", "paragraph"],
  );
  assert.equal(blocks[1].kind === "list" && blocks[1].items.length, 2);
});

test("a list that starts at 3 keeps its number", () => {
  const [list] = parseAnswer("3. third\n4. fourth");
  assert.equal(list.kind === "list" && list.start, 3);
});

test("stars inside a word stay literal; bold italic works", () => {
  assert.deepEqual(parseInline("2*3*4 and ***both***"), [
    { kind: "text", text: "2*3*4 and " },
    { kind: "strong", children: [{ kind: "em", children: [{ kind: "text", text: "both" }] }] },
  ]);
});

test("a fenced code block stays literal", () => {
  const blocks = parseAnswer("Run:\n```python\n# compute refund\nx = a * b * c\n- not a bullet\n```\nDone.");
  assert.deepEqual(blocks[1], { kind: "code", text: "# compute refund\nx = a * b * c\n- not a bullet" });
  assert.deepEqual(
    blocks.map((b) => b.kind),
    ["paragraph", "code", "paragraph"],
  );
});

test("a wrapped line starting with a number other than 1 stays in its paragraph", () => {
  const blocks = parseAnswer("Refunds usually take\n5. business days is the limit");
  assert.deepEqual(
    blocks.map((b) => b.kind),
    ["paragraph"],
  );
});

test("backslash escapes keep marks literal", () => {
  assert.deepEqual(parseInline("Use the \\*.csv export, \\*not italic\\*"), [
    { kind: "text", text: "Use the *.csv export, *not italic*" },
  ]);
});

test("thousands of stray stars parse quickly and stay literal", () => {
  const text = "*a ".repeat(5000);
  const started = performance.now();
  const out = parseInline(text);
  assert.ok(performance.now() - started < 500);
  assert.deepEqual(out, [{ kind: "text", text }]);
});

