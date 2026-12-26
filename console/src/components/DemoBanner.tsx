"use client";

import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import type { Meta } from "@/lib/types";

export function DemoBanner() {
  const [scripted, setScripted] = useState(false);
  useEffect(() => {
    api<Meta>("/meta")
      .then((meta) => setScripted(meta.llm_backend === "scripted"))
      .catch(() => undefined);
  }, []);
  if (!scripted) return null;
  return (
    <div
      role="status"
      data-testid="demo-banner"
      className="panel mb-4"
      style={{ borderColor: "var(--warning)", borderWidth: 2 }}
    >
      <strong>
        <span aria-hidden>▲ </span>Scripted demo answers, not a model
      </strong>
      <span className="muted"> — reports and answers are written by fixed rules.</span>
    </div>
  );
}
