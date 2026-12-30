import { useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { useGmailSecret, useMailCancel, useMailConnect, useMailDisconnect, useMailEmails, useMailStatus, useMailSync, type MailStatus } from "../../api/mail";
import { useSaveConfig } from "../../api/queries";
import { EmailRow } from "../../components/EmailCard";
import * as Icon from "../../components/icons";
import { Button, cx, ErrorState, Loading } from "../../components/ui";
import { ago } from "../../lib/format";

const field = "h-8 rounded-[8px] border border-transparent bg-white/[0.06] px-2.5 text-[13px] text-ink outline-none transition-colors placeholder:text-ink-3 hover:bg-white/[0.08] focus:border-champagne/50";

function Panel({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="mb-6">
      <div className="mb-2.5 flex items-center justify-between px-1">
        <h2 className="text-[15px] font-medium tracking-[-0.02em] text-ink">{title}</h2>
        {actions}
      </div>
      <div className="surface px-5 py-4">{children}</div>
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

const link = "text-ink underline-offset-2 hover:underline";

/** Outlook or Gmail: which mailbox InternPilot reads. Switching keeps emails already matched. */
function ProviderSwitch({ s }: { s: MailStatus }) {
  const save = useSaveConfig();
  const qc = useQueryClient();
  return (
    <div role="radiogroup" aria-label="Mailbox" className="inline-flex rounded-[9px] bg-white/[0.05] p-0.5 text-[12.5px]">
      {(["gmail", "outlook"] as const).map((p) => (
        <button key={p} role="radio" aria-checked={s.provider === p} disabled={save.isPending || s.provider === p}
          onClick={() => save.mutate({ patch: { mail: { provider: p } } }, { onSuccess: () => void qc.invalidateQueries({ queryKey: ["mail"] }) })}
          className={cx("rounded-[7px] px-3 py-1 transition-colors", s.provider === p ? "bg-white/[0.12] text-ink" : "text-ink-3 hover:text-ink")}>
          {p === "gmail" ? "Gmail" : "Outlook"}
        </button>
      ))}
    </div>
  );
}

function GmailSetup({ s }: { s: MailStatus }) {
  const save = useSaveConfig();
  const secret = useGmailSecret();
  const qc = useQueryClient();
  const [id, setId] = useState(s.google_client_id ?? "");
  const [sec, setSec] = useState("");
  const done = () => void qc.invalidateQueries({ queryKey: ["mail"] });
  const submit = () => {
    const saveSecret = () => (sec ? secret.mutate(sec, { onSuccess: () => { setSec(""); done(); } }) : done());
    if (id && id !== s.google_client_id) save.mutate({ patch: { mail: { provider: "gmail", google_client_id: id } } }, { onSuccess: saveSecret });
    else saveSecret();
  };
  return (
    <div className="space-y-4 text-[13px] leading-relaxed text-ink-2">
      <p>Gmail sign-in goes through a Google Cloud project that you own (free, about ten minutes, once):</p>
      <ol className="list-decimal space-y-1.5 pl-5">
        <li>Open the <a className={link} href="https://console.cloud.google.com/projectcreate" target="_blank" rel="noreferrer">Google Cloud console</a> with your Gmail account and create a project (for example "InternPilot").</li>
        <li>Enable the <a className={link} href="https://console.cloud.google.com/apis/library/gmail.googleapis.com" target="_blank" rel="noreferrer">Gmail API</a> for it.</li>
        <li>In <a className={link} href="https://console.cloud.google.com/auth/overview" target="_blank" rel="noreferrer">Google Auth Platform</a>, choose <b className="text-ink">Get started</b>: any app name, your email, audience <b className="text-ink">External</b>. Under <b className="text-ink">Audience › Test users</b>, add your Gmail address.</li>
        <li>Under <b className="text-ink">Clients</b>, create a client of type <b className="text-ink">Desktop app</b>. Copy its client ID and client secret below.</li>
      </ol>
      <p className="text-[12.5px] text-ink-3">InternPilot asks only for <span className="font-mono">gmail.readonly</span>. While the app is in Testing, Google ends the sign-in after 7 days and you connect again; publishing it (Audience › Publish app) avoids that, and Google then shows its "unverified app" notice for your own app, which you can continue past.</p>
      <div className="flex flex-wrap items-center gap-2">
        <input aria-label="Google client ID" value={id} onChange={(e) => setId(e.target.value.trim())} placeholder="123456789012-….apps.googleusercontent.com" className={cx(field, "w-[360px] font-mono text-[12px]")} />
        <input aria-label="Google client secret" type="password" autoComplete="off" value={sec} onChange={(e) => setSec(e.target.value.trim())} placeholder={s.has_google_secret ? "Saved in Keychain" : "Client secret"} className={cx(field, "w-48 font-mono text-[12px]")} />
        <Button variant="primary" disabled={!id || (!sec && !s.has_google_secret) || save.isPending || secret.isPending} onClick={submit}>Save</Button>
      </div>
      <p className="text-[12px] text-ink-3">The client secret goes to your macOS Keychain, not config.yaml.</p>
      {(save.error || secret.error) && <ErrorState error={save.error ?? secret.error} />}
    </div>
  );
}

/** Hosted accounts: nothing to set up, so say what happens next and who can help. */
function GmailHint() {
  return (
    <ul className="list-disc space-y-1 pl-5 text-[12.5px] text-ink-3">
      <li>Choose the Gmail account you apply with, and tick the box that lets InternPilot view your email messages.</li>
      <li>Google may say it hasn't verified the app. If you trust this beta, choose Advanced, then continue.</li>
      <li>If Google says access is blocked, ask the administrator to add your Gmail address. School accounts may also need the school's approval.</li>
    </ul>
  );
}

function GoogleSignIn({ url, expires }: { url: string; expires?: number }) {
  const cancel = useMailCancel();
  const mins = expires ? Math.max(0, Math.round((expires * 1000 - Date.now()) / 60000)) : null;
  return (
    <div className="space-y-3">
      <p className="text-[13px] text-ink-2">Sign in on Google's page with your Gmail account and allow read-only access. Type your password only on Google's page; it sends you back here when you're done.</p>
      <div className="flex flex-wrap items-center gap-3">
        <a href={url} target="_blank" rel="noreferrer"><Button variant="primary"><Icon.ArrowUpRight size={13} /> Open Google sign-in</Button></a>
        <Button variant="ghost" disabled={cancel.isPending} onClick={() => cancel.mutate()}>Cancel</Button>
      </div>
      <p className="text-[12px] text-ink-3">Waiting for you to finish{mins !== null ? `; about ${mins} min left` : ""}.</p>
    </div>
  );
}

function SignIn({ code, uri, expires }: { code: string; uri: string; expires?: number }) {
  const cancel = useMailCancel();
  const [copied, setCopied] = useState(false);
  const mins = expires ? Math.max(0, Math.round((expires * 1000 - Date.now()) / 60000)) : null;
  return (
    <div className="space-y-3">
      <p className="text-[13px] text-ink-2">Open Microsoft's sign-in page, enter this code, and sign in with your account. Type your password and any MFA prompt only on Microsoft's page.</p>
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
  const googleWaiting = s.sign_in?.state === "waiting" && s.sign_in.auth_url;
  return (
    <div>
      <div className="mb-8">
        <h1 className="font-display text-[40px] leading-none">Email</h1>
        <p className="mt-2 max-w-2xl text-[14px] text-ink-2">{s.managed ? "Connect your own Gmail" : "Connect Gmail or Outlook"} so InternPilot notices application confirmations, rejections, interview invitations and verification codes, and links each one to its application.</p>
      </div>

      <Panel title={s.managed && !s.configured ? "Inbox" : s.label} actions={s.connected ? (
        <div className="flex gap-2">
          <Button disabled={sync.isPending} onClick={() => sync.mutate()}><Icon.Retry size={13} /> {sync.isPending ? "Syncing…" : "Sync now"}</Button>
          <Button variant="ghost" disabled={disconnect.isPending} onClick={() => disconnect.mutate()}>Disconnect</Button>
        </div>
      ) : s.managed ? null : <ProviderSwitch s={s} />}>
        {!s.configured && s.managed ? (
          <p className="text-[13px] text-ink-2">Connecting an inbox isn't available here yet. The administrator has to turn it on; there's nothing for you to set up.</p>
        ) : !s.configured ? (s.provider === "gmail" ? <GmailSetup s={s} /> : <Setup tenant={s.tenant} />) : s.connected ? (
          <div className="space-y-1.5 text-[13px]">
            <div className="flex items-center gap-2 text-ink"><span className="text-good">✓</span> Connected{s.account ? <> as <span className="font-medium">{s.account}</span></> : null}</div>
            <div className="text-ink-2">Last checked {s.last_sync ? ago(s.last_sync * 1000) : "not yet"}{s.last_result ? ` · ${s.last_result.listed} new message(s), ${s.last_result.stored} about applications${s.last_result.updated ? `, ${s.last_result.updated} status update(s)` : ""}` : ""}</div>
            {s.last_error && <div className="text-warn">{s.last_error}</div>}
          </div>
        ) : googleWaiting ? <GoogleSignIn url={s.sign_in!.auth_url!} expires={s.sign_in!.expires_at} /> : waiting ? <SignIn code={s.sign_in!.user_code!} uri={s.sign_in!.verification_uri!} expires={s.sign_in!.expires_at} /> : (
          <div className="space-y-3">
            {s.sign_in?.state === "error" && <div className="text-[13px] text-warn">{s.sign_in.message}</div>}
            {s.last_error && <div className="text-[13px] text-warn">{s.last_error}</div>}
            <div className="flex items-center gap-3">
              <Button variant="primary" disabled={connect.isPending} onClick={() => connect.mutate()}>Connect {s.label}</Button>
              {s.managed ? null : s.provider === "outlook" ? <span className="text-[12px] text-ink-3">Tenant: <span className="font-mono">{s.tenant}</span></span>
                : <span className="text-[12px] text-ink-3">Client: <span className="font-mono">{(s.google_client_id ?? "").split("-")[0]}…</span></span>}
            </div>
            {s.managed && s.provider === "gmail" && <GmailHint />}
          </div>
        )}
        {(connect.error || sync.error || disconnect.error) && <div className="mt-3"><ErrorState error={connect.error ?? sync.error ?? disconnect.error} /></div>}
      </Panel>

      <Panel title="What InternPilot reads">
        <p className="text-[13px] leading-relaxed text-ink-2">{s.reads}</p>
        <p className="mt-2 text-[12px] text-ink-3">Permissions requested: {s.scopes.join(", ")}. {s.managed ? "The sign-in token is encrypted and kept in your account only." : "The sign-in token is kept in your macOS Keychain and never written to a file."} Email text is treated as untrusted: InternPilot never follows instructions in an email.</p>
      </Panel>

      <Panel title="Recent emails about your applications">
        {emails.isLoading ? <Loading rows={3} /> : emails.data?.length ? (
          <div className="divide-y divide-white/[0.06]">{emails.data.map((e) => <EmailRow key={e.id} e={e} />)}</div>
        ) : <p className="text-[13px] text-ink-3">{s.connected ? "None yet. New employer emails appear here within a few minutes." : s.managed && !s.configured ? "They appear here once an inbox is connected." : `Connect ${s.label} to see them here.`}</p>}
      </Panel>
    </div>
  );
}
