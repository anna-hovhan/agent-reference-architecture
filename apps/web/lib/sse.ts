/** A minimal parser for the API's server-sent events (`event:` + one `data:` JSON line). */

export type SseEvent = { event: string; data: Record<string, unknown> };

export class SseParser {
  private buffer = "";

  /** Feed a decoded chunk; returns the complete events it finished. */
  push(chunk: string): SseEvent[] {
    this.buffer += chunk.replace(/\r\n/g, "\n");
    const out: SseEvent[] = [];
    let index = this.buffer.indexOf("\n\n");
    while (index !== -1) {
      const block = this.buffer.slice(0, index);
      this.buffer = this.buffer.slice(index + 2);
      const parsed = parseBlock(block);
      if (parsed) out.push(parsed);
      index = this.buffer.indexOf("\n\n");
    }
    return out;
  }
}

function parseBlock(block: string): SseEvent | null {
  let event = "message";
  const data: string[] = [];
  for (const line of block.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  if (data.length === 0) return null;
  try {
    const value: unknown = JSON.parse(data.join("\n"));
    if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
    return { event, data: value as Record<string, unknown> };
  } catch {
    return null;
  }
}

/** Read a streamed response body and hand each event to `onEvent`. */
export async function readEvents(response: Response, onEvent: (event: SseEvent) => void): Promise<void> {
  if (!response.body) return;
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  const parser = new SseParser();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    for (const event of parser.push(decoder.decode(value, { stream: true }))) onEvent(event);
  }
  for (const event of parser.push(decoder.decode() + "\n\n")) onEvent(event);
}
