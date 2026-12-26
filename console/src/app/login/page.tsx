"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { api } from "@/lib/api";

export default function Login() {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const router = useRouter();

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      await api("/auth/login", {
        username: form.get("username"),
        password: form.get("password"),
      });
      router.replace("/");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "login failed");
      setBusy(false);
    }
  };

  return (
    <main className="mx-auto mt-24 max-w-sm p-4">
      <form className="panel flex flex-col gap-3" onSubmit={submit} method="post">
        <h1 className="text-xl font-semibold">SentinelStream console</h1>
        <label className="flex flex-col gap-1">
          Username
          <input className="field" name="username" autoComplete="username" required />
        </label>
        <label className="flex flex-col gap-1">
          Password
          <input
            className="field"
            name="password"
            type="password"
            autoComplete="current-password"
            required
          />
        </label>
        {error && <p role="alert">{error}</p>}
        <button className="button" type="submit" disabled={busy}>
          Log in
        </button>
      </form>
    </main>
  );
}
