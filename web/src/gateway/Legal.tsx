// Beta terms and privacy notice: plain language, clearly a beta, no guarantees.
import type { ReactNode } from "react";
import { AuthShell } from "./AuthPages";

function H({ children }: { children: ReactNode }) {
  return <h2 className="mb-1.5 mt-5 text-[14.5px] font-semibold text-ink first:mt-0">{children}</h2>;
}
function P({ children }: { children: ReactNode }) {
  return <p className="mb-2 text-[13.5px] leading-relaxed text-ink-2">{children}</p>;
}

export function Terms() {
  return (
    <AuthShell wide title="Beta terms" sub="Version beta-2026-12. Short, because the beta is small.">
      <H>What this is</H>
      <P>InternPilot is an early, invitation-only beta of a tool that finds internships, ranks them against your profile, and helps you fill applications and draft outreach. It is experimental software run by one person, offered free of charge, and it will have bugs.</P>
      <H>No guarantees</H>
      <P>InternPilot is provided as is. It may be unavailable, lose data, rank listings poorly, misread a form, or stop working altogether. It does not guarantee interviews, offers or the accuracy of listings, which come from employers' public job boards. Check anything important yourself before you rely on it.</P>
      <H>You stay in charge</H>
      <P>During the beta your agent fills applications in dry-run mode: forms are filled and saved, never submitted, unless the administrator turns on submissions and you choose them. Outreach is only ever drafted; you send every message yourself. You're responsible for what you submit and send, and for the accuracy of the information in your profile.</P>
      <H>Fair use</H>
      <P>Use your own account only, don't share it, and don't try to access other people's data, overload the service, or get around its limits or the access rules of the sites it reads. Accounts that break these terms can be suspended. Beta accounts have daily limits on applications, AI use and storage.</P>
      <H>Ending</H>
      <P>You can delete your account at any time from Account. The beta can end, or an account can be closed, with notice where possible; you can download your data before then.</P>
      <H>Changes</H>
      <P>If these terms change in a way that matters, you'll be told when you next sign in.</P>
    </AuthShell>
  );
}

export function Privacy() {
  return (
    <AuthShell wide title="Privacy" sub="What InternPilot keeps about you, and who can see it.">
      <H>What's stored</H>
      <P>Your account (email, name, a hashed password, sign-in sessions), and what you give your agent: your profile, resume and documents, saved answers, matches, applications and receipts, outreach drafts, and settings. Work authorization and optional self-identification answers are kept encrypted, and you can always decline to answer them.</P>
      <H>Who can see it</H>
      <P>Each account has separate storage and its own agent. The administrator can see account-level facts (email, when you joined and signed in, usage and cost totals, storage used) to run the beta, but the admin dashboard doesn't show your profile, resume, answers or applications.</P>
      <H>How sensitive answers are used</H>
      <P>Optional self-identification answers are used to fill the corresponding fields on applications. InternPilot also uses work authorization, citizenship, sponsorship and clearance information to check eligibility against job requirements and answer related application questions.</P>
      <H>Other services</H>
      <P>To rank listings and draft text, parts of your profile and of job postings may be sent to an AI provider (Anthropic) under its API terms, which exclude training on that data. Self-identification answers (gender, race and ethnicity, veteran status, disability, pronouns) are filled into forms locally and never sent to the AI provider; work-authorization answers can be included when your agent drafts a reply to an application question about them. If you connect your email, InternPilot checks the sender, subject and preview of new messages (up to 30 days back the first time), opens the ones that look related to your applications, and keeps a short excerpt of those. When it isn't clear what one of them is about, its text may be sent to the AI provider to sort it. Access is read-only: InternPilot can't send, change or delete your email. Disconnect at any time in Settings, or remove InternPilot in your Google Account. Email for sign-in links may be delivered through an email provider.</P>
      <H>Your controls</H>
      <P>From Account you can download everything, revoke your agent's permission, sign out other devices, and delete your account, which removes your data from the service. Backups are encrypted; the service keeps the last 14 nightly copies and the copies taken before the last 6 updates, so deleted data leaves the backups as they rotate out (usually within two weeks).</P>
      <H>Security</H>
      <P>Passwords are hashed with Argon2id. Sign-in links are single-use. Invitations expire and have a limit on how many times they can be used. The service stores hashes of these codes and links and uses HTTPS. No system is perfectly secure; tell the administrator through Feedback if you notice anything wrong.</P>
    </AuthShell>
  );
}
