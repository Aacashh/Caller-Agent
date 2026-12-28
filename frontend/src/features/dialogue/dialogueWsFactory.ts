/**
 * Ticket #4: lightweight WebSocket factory wrapper injecting explicit providers.llm
 * and fixture_id into the outgoing session.start control frame without editing callClient.ts.
 */

import type { DialogueProviderId } from "../../contracts/protocol.ts";

export function createDialogueWsFactory(
  llmProvider: DialogueProviderId,
  fixtureId: string,
): ((url: string) => WebSocket) | undefined {
  if (llmProvider === "canned-local") {
    return undefined;
  }

  return (url: string): WebSocket => {
    const ws = new WebSocket(url);
    const originalSend = ws.send.bind(ws);
    let patchedStart = false;

    ws.send = (data: string | ArrayBufferLike | Blob | ArrayBufferView): void => {
      if (!patchedStart && typeof data === "string") {
        try {
          const parsed = JSON.parse(data) as Record<string, unknown>;
          if (parsed.type === "session.start") {
            patchedStart = true;
            const existingProviders =
              (parsed.providers as Record<string, unknown> | undefined) ?? {};
            const next = {
              ...parsed,
              fixture_id: fixtureId,
              providers: {
                ...existingProviders,
                llm: llmProvider,
                turn_mode: "manual_test",
              },
            };
            originalSend(JSON.stringify(next));
            return;
          }
        } catch {
          // Pass non-JSON frames through untouched.
        }
      }
      originalSend(data);
    };

    return ws;
  };
}
