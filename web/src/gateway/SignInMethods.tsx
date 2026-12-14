import { useRef, useEffect } from "react";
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

export function SignInMethods({ account = false, protectedAccount = false, onGoogle }: {
  account?: boolean; protectedAccount?: boolean; onGoogle?: (enabled: boolean) => void;
}) {
  const options = useQuery({queryKey: ["gw", "signin", account], queryFn: () => gw<Options>("/gw/signin/options"), retry: false});
  const box = useRef<HTMLDivElement>(null);
  const action = useMutation({
    mutationFn: async (method: string) => {
      const input = box.current?.querySelector("input");
      const password = input?.value ?? "";
      if (account && !password) throw new Error("Enter your InternPilot password first.");
      if (method === "passkey") await passkey(account, password);
      else if (method.startsWith("remove")) await gw("/gw/signin/remove", {password, passkey: method === "remove-passkey"});
      else {
        const {url} = await gw<{url: string}>(`/gw/signin/${method}/start`, { link: account, password });
        window.location.assign(url);
        return;
      }
      if (!account) window.location.replace("/");
      else { if (input) input.value = ""; await options.refetch(); }
    },
  });
  const available = options.data;
  useEffect(() => {
    if (available) onGoogle?.(available.providers.includes("google"));
  }, [available, onGoogle]);
  if (!available) return null;
  const supported = available.passkey && typeof PublicKeyCredential !== "undefined" &&
    typeof PublicKeyCredential.parseRequestOptionsFromJSON === "function";
  const social = available.providers.filter(id => !protectedAccount || id === "google");
  if (!supported && !social.length) return null;
  const button = (id: string, text: string) => (
    <Button key={id} disabled={action.isPending}
      className={id === "google" ? "min-h-11 w-full !bg-[#ffffff] !border-[#747775] !text-[#1f1f1f] hover:!bg-[#f5f5f5]" : "min-h-11 w-full !border-line-strong"}
      onClick={() => action.mutate(id)}>
      {id === "google" && <img src="/assets/companies/google.svg" width="20" height="20" alt="" />}
      {text}
    </Button>
  );
  return <div ref={box} className="mb-5 grid gap-2">
    {account && <>
      <p>Verify your password to change sign-in methods. A passkey lets you use your device’s fingerprint, face recognition or PIN.</p>
      <Input type="password" autoComplete="current-password" aria-label="Current password for sign-in methods"
        placeholder="Current InternPilot password" />
    </>}
    {social.map(id => button(id, (account ? "Link " : "Continue with ") + providers[id]))}
    {supported && (account && available.registered
      ? button("remove-passkey", "Remove passkey")
      : button("passkey", account ? "Create a passkey" : "Sign in with a passkey"))}
    {account && social.length > 0 && button("remove-providers", "Unlink social accounts")}
    {action.error && <p role="alert">{action.error instanceof DOMException ? "Passkey canceled or unavailable. Try again or use email." : action.error.message}</p>}
    {account && action.isSuccess && <p role="status">Sign-in settings updated.</p>}
    {!account && !available.providers.includes("google") && <p className="mt-3 text-center text-sm text-ink-2">or use email</p>}
  </div>;
}
