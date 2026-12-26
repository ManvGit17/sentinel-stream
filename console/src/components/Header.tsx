"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import type { Me } from "@/lib/types";

export function useMe(): Me | null {
  const [me, setMe] = useState<Me | null>(null);
  useEffect(() => {
    api<Me>("/me")
      .then(setMe)
      .catch(() => undefined);
  }, []);
  return me;
}

export function Header({ me }: { me: Me | null }) {
  const router = useRouter();
  const logout = async () => {
    await api("/auth/logout", undefined, "POST").catch(() => undefined);
    router.replace("/login");
  };
  return (
    <header className="mb-4 flex items-center justify-between">
      <h1 className="text-xl font-semibold">
        <Link href="/">SentinelStream</Link>
      </h1>
      {me && (
        <div className="flex items-center gap-3 text-sm">
          <span className="muted">
            {me.username} ({me.role})
          </span>
          <button className="button" onClick={logout}>
            Log out
          </button>
        </div>
      )}
    </header>
  );
}
