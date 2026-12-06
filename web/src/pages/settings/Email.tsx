import { useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { useMailCancel, useMailConnect, useMailDisconnect, useMailEmails, useMailStatus, useMailSync } from "../../api/mail";
import { useSaveConfig } from "../../api/queries";
import { EmailRow } from "../../components/EmailCard";
import * as Icon from "../../components/icons";
import { Button, cx, ErrorState, Loading } from "../../components/ui";
import { ago } from "../../lib/format";

const field = "h-8 rounded-[8px] border border-transparent bg-white/[0.06] px-2.5 text-[13px] text-ink outline-none transition-colors placeholder:text-ink-3 hover:bg-white/[0.08] focus:border-white/25";

function Panel({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="mb-6">
      <div className="mb-2.5 flex items-center justify-between px-1">
        <h2 className="text-[15px] font-medium tracking-[-0.02em] text-ink">{title}</h2>
        {actions}
      </div>
      <div className="rounded-[14px] bg-white/[0.03] px-5 py-4">{children}</div>
    </section>
  );
}

function Setup({ tenant }: { tenant: string }) {
  const save = useSaveConfig();
  const qc = useQueryClient();
  const [id, setId] = useState("");
  const [t, setT] = useState(tenant);
  return (
    <div className="space-y-4 text-[13px] leading-relaxed text-ink-2">
      <p>Outlook sign-in goes through a Microsoft app registration that you own. It takes about five minutes, once:</p>
      <ol className="list-decimal space-y-1.5 pl-5">
        <li>Open <a className="text-ink underline-offset-2 hover:underline" href="https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade" target="_blank" rel="noreferrer">Microsoft Entra › App registrations</a> and choose <b className="text-ink">New registration</b>. Name it anything (for example "InternPilot").</li>
        <li>Supported account types: <b className="text-ink">Accounts in any organizational directory</b>. Leave Redirect URI empty.</li>
        <li>In <b className="text-ink">Authentication</b>, turn on <b className="text-ink">Allow public client flows</b>.</li>
        <li>In <b className="text-ink">API permissions</b>, add Microsoft Graph › Delegated › <b className="text-ink">Mail.Read</b>. Nothing else is needed.</li>
        <li>Copy the <b className="text-ink">Application (client) ID</b> from Overview and paste it below.</li>
      </ol>
      <p className="text-[12.5px] text-ink-3">
        If your school doesn't let students register apps, register it with a free personal Azure account instead. Either way, your school may require an administrator to approve Mail.Read the first time you sign in. Microsoft's sign-in page then shows a request form; InternPilot can't get around that.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <input aria-label="Application (client) ID" value={id} onChange={(e) => setId(e.target.value.trim())} placeholder="00000000-0000-0000-0000-000000000000" className={cx(field, "w-[330px] font-mono text-[12px]")} />
        <input aria-label="Tenant" value={t} onChange={(e) => setT(e.target.value.trim())} title="organizations, or your school's domain or tenant ID if the registration accepts only your organization" className={cx(field, "w-40 font-mono text-[12px]")} />
        <Button variant="primary" disabled={!id || save.isPending} onClick={() => save.mutate({ patch: { mail: { client_id: id, tenant: t || "organizations" } } }, { onSuccess: () => void qc.invalidateQueries({ queryKey: ["mail"] }) })}>Save</Button>
      </div>
      {save.error && <ErrorState error={save.error} />}
    </div>
  );
}

function SignIn({ code, uri, expires }: { code: string; uri: string; expires?: number }) {
  const cancel = useMailCancel();
  const [copied, setCopied] = useState(false);
  const mins = expires ? Math.max(0, Math.round((expires * 1000 - Date.now()) / 60000)) : null;
  return (
    <div className="space-y-3">
      <p className="text-[13px] text-ink-2">Open Microsoft's sign-in page, enter this code, and sign in with your school account. Type your password and any MFA prompt only on Microsoft's page.</p>
      <div className="flex flex-wrap items-center gap-3">
        <code aria-label="Sign-in code" className="rounded-[10px] bg-white/[0.08] px-4 py-2 font-mono text-[22px] tracking-[0.18em] text-ink">{code}</code>
        <Button onClick={() => { void navigator.clipboard?.writeText(code); setCopied(true); }}>{copied ? <Icon.Check size={13} /> : <Icon.Copy size={13} />} Copy</Button>
        <a href={uri} target="_blank" rel="noreferrer"><Button variant="primary"><Icon.ArrowUpRight size={13} /> Open {uri.replace(/^https:\/\//, "")}</Button></a>
        <Button variant="ghost" disabled={cancel.isPending} onClick={() => cancel.mutate()}>Cancel</Button>
      </div>
      <p className="text-[12px] text-ink-3">Waiting for you to finish{mins !== null ? `; the code expires in about ${mins} min` : ""}.</p>
    </div>
  );
}

export default function Email() {
  const st = useMailStatus();
  const emails = useMailEmails(25);
  const connect = useMailConnect();
  const sync = useMailSync();
  const disconnect = useMailDisconnect();
  if (st.isLoading) return <Loading rows={6} />;
  if (st.error) return <ErrorState error={st.error} />;
  const s = st.data!;
  const waiting = s.sign_in?.state === "waiting" && s.sign_in.user_code;
  return (
    <div>
      <div className="mb-8">
        <h1 className="text-[28px] font-medium leading-[1.1] tracking-[-0.04em]">Email</h1>
        <p className="mt-2 max-w-2xl text-[14px] text-ink-2">Connect Outlook so InternPilot notices application confirmations, rejections, interview invitations and verification codes, and links each one to its application.</p>
      </div>

      <Panel title="Outlook" actions={s.connected ? (
        <div className="flex gap-2">
          <Button disabled={sync.isPending} onClick={() => sync.mutate()}><Icon.Retry size={13} /> {sync.isPending ? "Syncing…" : "Sync now"}</Button>
          <Button variant="ghost" disabled={disconnect.isPending} onClick={() => disconnect.mutate()}>Disconnect</Button>
        </div>
      ) : null}>
        {!s.configured ? <Setup tenant={s.tenant} /> : s.connected ? (
          <div className="space-y-1.5 text-[13px]">
            <div className="flex items-center gap-2 text-ink"><span className="text-good">✓</span> Connected{s.account ? <> as <span className="font-medium">{s.account}</span></> : null}</div>
            <div className="text-ink-2">Last checked {s.last_sync ? ago(s.last_sync * 1000) : "not yet"}{s.last_result ? ` · ${s.last_result.listed} new message(s), ${s.last_result.stored} about applications${s.last_result.updated ? `, ${s.last_result.updated} status update(s)` : ""}` : ""}</div>
            {s.last_error && <div className="text-warn">{s.last_error}</div>}
          </div>
        ) : waiting ? <SignIn code={s.sign_in!.user_code!} uri={s.sign_in!.verification_uri!} expires={s.sign_in!.expires_at} /> : (
          <div className="space-y-3">
            {s.sign_in?.state === "error" && <div className="text-[13px] text-warn">{s.sign_in.message}</div>}
            {s.last_error && <div className="text-[13px] text-warn">{s.last_error}</div>}
            <div className="flex items-center gap-3">
              <Button variant="primary" disabled={connect.isPending} onClick={() => connect.mutate()}>Connect Outlook</Button>
              <span className="text-[12px] text-ink-3">Tenant: <span className="font-mono">{s.tenant}</span></span>
            </div>
          </div>
        )}
        {(connect.error || sync.error || disconnect.error) && <div className="mt-3"><ErrorState error={connect.error ?? sync.error ?? disconnect.error} /></div>}
      </Panel>

      <Panel title="What InternPilot reads">
        <p className="text-[13px] leading-relaxed text-ink-2">{s.reads}</p>
        <p className="mt-2 text-[12px] text-ink-3">Permissions requested: {s.scopes.join(", ")}. The sign-in token is kept in your macOS Keychain and never written to a file. Email text is treated as untrusted: InternPilot never follows instructions in an email.</p>
      </Panel>

      <Panel title="Recent emails about your applications">
        {emails.isLoading ? <Loading rows={3} /> : emails.data?.length ? (
          <div className="divide-y divide-white/[0.06]">{emails.data.map((e) => <EmailRow key={e.id} e={e} />)}</div>
        ) : <p className="text-[13px] text-ink-3">{s.connected ? "None yet. New employer emails appear here within a few minutes." : "Connect Outlook to see them here."}</p>}
      </Panel>
    </div>
  );
}
