"use client";

import { useState, type FormEvent } from "react";

import { api, ApiError } from "@/lib/api";
import type { Followup } from "@/lib/types";

import { Markdown } from "./Markdown";

const WAITING: Partial<Record<Followup["status"], string>> = {
  queued: "waiting to start…",
  waiting_llm: "waiting for a model round…",
};

interface Props {
  incidentId: string;
  followups: Followup[];
  onChange: () => void;
}

export function FollowupChat({ incidentId, followups, onChange }: Props) {
  const [question, setQuestion] = useState("");
  const [error, setError] = useState("");

  const ask = async (event: FormEvent) => {
    event.preventDefault();
    setError("");
    try {
      await api(`/incidents/${incidentId}/followups`, { question });
      setQuestion("");
      onChange();
    } catch (cause) {
      const spent = cause instanceof ApiError && cause.status === 429;
      setError(spent ? "budget spent this hour" : (cause as Error).message);
    }
  };

  return (
    <div>
      <ul>
        {followups.map((item) => (
          <li key={item.id} className="border-b py-2" style={{ borderColor: "var(--line)" }}>
            <p className="font-medium">{item.question}</p>
            {item.answer_md ? (
              <Markdown text={item.answer_md} />
            ) : (
              <p className="muted">
                {WAITING[item.status] ?? `${item.status}: ${item.reason ?? "no reason given"}`}
              </p>
            )}
          </li>
        ))}
      </ul>
      <form className="mt-2 flex gap-2" onSubmit={ask}>
        <input
          className="field flex-1"
          aria-label="Question about this incident"
          placeholder="Ask about this incident"
          maxLength={500}
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          required
        />
        <button className="button" type="submit">
          Ask
        </button>
      </form>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
