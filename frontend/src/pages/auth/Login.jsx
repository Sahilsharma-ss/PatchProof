import { AuthLink, AuthShell, Divider, Field, ProviderButtons, UnavailableNote } from "./AuthShell";
import { Button } from "../../components/common/Button";

export default function Login() {
  return (
    <AuthShell
      title="Log in to PatchProof"
      subtitle="Continue with GitHub to connect your repositories."
      footer={<>New here? <AuthLink to="/signup">Create an account</AuthLink></>}
    >
      <ProviderButtons verb="Continue" />
      <Divider />

      <form onSubmit={(e) => e.preventDefault()} className="space-y-4" aria-describedby="email-login-note">
        <Field id="email" label="Email" type="email" placeholder="you@company.com" autoComplete="email" />
        <Field id="password" label="Password" type="password" placeholder="Password" autoComplete="current-password" />
        <div className="flex items-center justify-between text-[13px] text-subtle">
          <label className="flex items-center gap-2">
            <input type="checkbox" disabled /> Remember me
          </label>
          <span title="Not available yet">Forgot password?</span>
        </div>
        <Button variant="secondary" size="lg" className="w-full" disabled>Log in</Button>
        <div id="email-login-note">
          <UnavailableNote>
            Email and password sign-in is not available yet. Use GitHub for now.
          </UnavailableNote>
        </div>
      </form>

      <p className="mt-6 text-xs leading-relaxed text-subtle">
        Signing in with GitHub proves who you are. It does not give PatchProof access to your repositories:
        access is granted separately, per repository, through the PatchProof GitHub App.
      </p>
    </AuthShell>
  );
}
