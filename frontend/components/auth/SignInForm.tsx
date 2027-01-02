"use client";

import { returnDestination } from "@/lib/auth/return-destination";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api/client";
import { stateKeyForError } from "@/lib/api/errors";
import { useAuth } from "./AuthProvider";
import { AuthCard, LabelledField } from "./AuthCard";
import { Alert } from "@/components/ui/Alert";
import { Button } from "@/components/ui/Button";
import { LoadingState } from "@/components/ui/States";
import { Input } from "@/components/ui/Field";
import { useT } from "@/components/i18n/I18nProvider";

export function SignInForm() {
  const router = useRouter();
  const params = useSearchParams();
  const { refresh } = useAuth();
  const t = useT();
  const [ready, setReady] = useState(false);
  const submitting = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // Until React can handle submit, render no editable fields or native form.
  // Readiness is independent of the initial account lookup.
  useEffect(() => { setReady(true); }, []);

  const onSubmit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (submitting.current) return;

    // The DOM owns both values, including autofill without change events.
    const email = e.currentTarget.querySelector<HTMLInputElement>("#email")!;
    const password = e.currentTarget.querySelector<HTMLInputElement>("#password")!;
    // The API supports identifiers outside the HTML email syntax, including quoted local parts.
    const missing = [email, password].find((field) => field.validity.valueMissing);
    if (missing) {
      missing.focus();
      setError(t(stateKeyForError("validation")));
      return;
    }

    submitting.current = true;
    setError(null);
    setBusy(true);
    try {
      await api.auth.login({ email: email.value, password: password.value });
      await refresh();
      const next = params.get("next");
      router.replace(returnDestination(next));
    } catch (err) {
      // Safe, generic message from the backend (no enumeration).
      setError(err instanceof ApiError ? err.message : t("auth.signInFailed"));
      submitting.current = false;
      setBusy(false);
    }
  };

  return (
    <AuthCard
      title={t("auth.signInTitle")}
      subtitle={t("auth.signInSubtitle")}
      footer={
        <>
          {t("auth.newHere")}{" "}
          <Link href="/register" className="font-semibold text-accent hover:underline">
            {t("auth.createAccount")}
          </Link>
        </>
      }
    >
      {ready ? (
        <form
          onSubmit={onSubmit}
          onKeyDown={(event) => {
            // A held key can outlast a refusal. Require a fresh press to retry.
            if (event.key === "Enter" && event.repeat) event.preventDefault();
          }}
          className="space-y-4"
          noValidate
        >
          {error ? <Alert tone="danger">{error}</Alert> : null}
          <LabelledField label={t("auth.email")} htmlFor="email">
            <Input
              id="email"
              type="email"
              inputMode="email"
              autoComplete="email"
              required
              readOnly={busy}
            />
          </LabelledField>
          <LabelledField label={t("auth.password")} htmlFor="password">
            <Input
              id="password"
              type="password"
              autoComplete="current-password"
              required
              readOnly={busy}
            />
          </LabelledField>
          <div className="flex items-center justify-between text-sm">
            <Link href="/forgot-password" className="text-accent hover:underline">
              {t("auth.forgotPassword")}
            </Link>
          </div>
          <Button type="submit" disabled={busy} className="w-full">
            {busy ? t("auth.signingIn") : t("common.signIn")}
          </Button>
        </form>
      ) : <LoadingState />}
    </AuthCard>
  );
}
