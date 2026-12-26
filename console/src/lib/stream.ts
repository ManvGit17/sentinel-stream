"use client";

import { useEffect, useRef } from "react";

import { api } from "./api";

export const EVENTS = [
  "alerts",
  "incident",
  "incident_status",
  "report",
  "proposal",
  "decision",
  "followup",
  "lag",
] as const;

export type EventName = (typeof EVENTS)[number];

const RETRY_MS = 3000;

/** One EventSource per page. Missed events are not replayed: `onReconnect` refetches. */
export function useStream(
  onEvent: (name: EventName, data: unknown) => void,
  onReconnect: () => void,
): void {
  const handlers = useRef({ onEvent, onReconnect });
  useEffect(() => {
    handlers.current = { onEvent, onReconnect };
  });
  useEffect(() => {
    let source: EventSource | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let broken = false;
    let stopped = false;
    const open = () => {
      source = new EventSource("/api/stream");
      source.onopen = () => {
        if (broken) handlers.current.onReconnect();
        broken = false;
      };
      source.onerror = () => {
        broken = true;
        // The browser retries by itself unless the answer was not a stream (401, 502).
        if (source?.readyState === EventSource.CLOSED && !stopped) {
          timer = setTimeout(() => {
            api("/me")
              .catch(() => undefined)
              .finally(() => {
                if (!stopped) open();
              });
          }, RETRY_MS);
        }
      };
      for (const name of EVENTS) {
        source.addEventListener(name, (event) => {
          handlers.current.onEvent(name, JSON.parse((event as MessageEvent<string>).data));
        });
      }
    };
    open();
    return () => {
      stopped = true;
      clearTimeout(timer);
      source?.close();
    };
  }, []);
}
