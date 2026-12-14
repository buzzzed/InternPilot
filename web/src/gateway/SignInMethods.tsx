import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button, Input } from "../components/ui";
import { gw } from "./api";

const providers: Record<string,string> = { google: "Google", microsoft: "Microsoft", linkedin: "LinkedIn" };
type Options = { passkey: boolean; registered: boolean; providers: string[] };

async function passkey(register: boolean, password: string) {
  const options = await gw<PublicKeyCredentialCreationOptionsJSON & PublicKeyCredentialRequestOptionsJSON>(
    "/gw/signin/passkey/begin", { register, password });
  const credential = register
    ? await navigator.credentials.create({publicKey: PublicKeyCredential.parseCreationOptionsFromJSON(options)})
    : await navigator.credentials.get({publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(options)});
  if (!(credential instanceof PublicKeyCredential)) throw new Error("Passkey unavailable.");
  await gw("/gw/signin/passkey/finish", {register, credential: credential.toJSON()});
}

export function SignInMethods({ account = false, protectedAccount = false }: {
  account?: boolean; protectedAccount?: boolean;
}) {
  const options = useQuery({queryKey: ["gw", "signin", account], queryFn: () => gw<Options>("/gw/signin/options"), retry: false});
  const [password, setPassword] = useState("");
  const action = useMutation({
    mutationFn: async (method: string) => {
      if (method === "passkey") await passkey(account, password);
      else if (method.startsWith("remove")) await gw("/gw/signin/remove", {password, passkey: method === "remove-passkey"});
      else {
        const {url} = await gw<{url: string}>(`/gw/signin/${method}/start`, { link: account, password });
        window.location.assign(url);
        return;
      }
      if (!account) window.location.replace("/");
      else { setPassword(""); await options.refetch(); }
    },
  });
  const available = options.data;
  if (!available) return null;
  const supported = available.passkey && typeof PublicKeyCredential !== "undefined" &&
    typeof PublicKeyCredential.parseRequestOptionsFromJSON === "function";
  const social = protectedAccount ? [] : available.providers;
  if (!supported && !social.length) return null;
  const button = (id: string, text: string) => (
    <Button key={id} disabled={action.isPending || (account && !password)}
      className="min-h-11 w-full !border-line-strong" onClick={() => action.mutate(id)}>{text}</Button>
  );
  return <div className="mb-5 grid gap-2">
    {account && <>
      <p>Verify your password to change sign-in methods. A passkey lets you use your device’s fingerprint, face recognition or PIN.</p>
      <Input type="password" autoComplete="current-password" aria-label="Current password for sign-in methods"
        placeholder="Current InternPilot password" value={password} onChange={e => setPassword(e.target.value)} />
    </>}
    {supported && (account && available.registered
      ? button("remove-passkey", "Remove passkey")
      : button("passkey", account ? "Create a passkey" : "Sign in with a passkey"))}
    {social.map(id => button(id, (account ? "Link " : "Continue with ") + providers[id]))}
    {account && social.length > 0 && button("remove-providers", "Unlink social accounts")}
    {action.error && <p role="alert">{action.error instanceof DOMException ? "Passkey canceled or unavailable. Try again or use email." : action.error.message}</p>}
    {account && action.isSuccess && <p role="status">Sign-in settings updated.</p>}
    {!account && <p className="mt-3 text-center text-sm text-ink-2">or use email</p>}
  </div>;
}
