// Read-only Outlook or Gmail: sign in (Microsoft's device code or Google's page), sync, and the matched emails.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, post } from "./client";
import type { MailEmail } from "./types";

export interface MailSignIn {
  state: "waiting" | "error";
  user_code?: string;
  verification_uri?: string;
  auth_url?: string; // Gmail: Google's sign-in page, which returns to a one-shot listener on 127.0.0.1
  expires_at?: number;
  message: string | null;
}
export interface MailStatus {
  provider: "outlook" | "gmail";
  label: string;
  managed: boolean; // hosted: InternPilot owns the Google connection; people only sign in to their own inbox
  google_client_id: string | null;
  has_google_secret: boolean;
  configured: boolean;
  connected: boolean;
  tenant: string;
  account: string | null;
  last_sync: number | null;
  last_error: string | null;
  last_result: { listed: number; relevant: number; stored: number; updated: number; llm: number } | null;
  sign_in: MailSignIn | null;
  reads: string;
  scopes: string[];
}

export const useMailStatus = () =>
  useQuery({
    queryKey: ["mail", "status"],
    queryFn: () => api<MailStatus>("/api/mail"),
    // While you are signing in on Microsoft's page, check every 2 s for the result.
    refetchInterval: (q) => (q.state.data?.sign_in?.state === "waiting" ? 2000 : false),
  });

export const useMailEmails = (limit = 25) =>
  useQuery({ queryKey: ["mail", "emails", limit], queryFn: () => api<MailEmail[]>(`/api/mail/emails?limit=${limit}`) });

function useMailAction<T>(path: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => post<T>(path),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["mail"] });
      void qc.invalidateQueries({ queryKey: ["attention"] });
    },
  });
}

export const useMailConnect = () => useMailAction<MailStatus>("/api/mail/connect");
export const useMailCancel = () => useMailAction<MailStatus>("/api/mail/cancel");
export function useGmailSecret() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (client_secret: string) => post<MailStatus>("/api/mail/gmail-secret", { client_secret }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["mail"] }),
  });
}

export const useMailDisconnect = () => useMailAction<MailStatus>("/api/mail/disconnect");
export const useMailSync = () => useMailAction<{ result: unknown; status: MailStatus }>("/api/mail/sync");

export function useDismissEmail() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => post(`/api/mail/emails/${id}/dismiss`),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["attention"] });
      void qc.invalidateQueries({ queryKey: ["mail"] });
    },
  });
}

export const KIND_LABEL: Record<string, string> = {
  confirmation: "Application received", interview: "Interview invitation", recruiter_response: "Recruiter reply",
  assessment: "Assessment", rejection: "Rejection", status_update: "Status update", needs_attention: "Needs you",
};
