import { AuthLink, AuthShell, Divider, Field, ProviderButtons, UnavailableNote } from "./AuthShell";
import { Button } from "../../components/common/Button";

export default function Signup() {
  return (
    <AuthShell
      title="Create your account"
      subtitle="GitHub is the only sign-up method available right now."
      footer={<>Already have an account? <AuthLink to="/login">Log in</AuthLink></>}
    >
      <ProviderButtons verb="Sign up" />
      <Divider />

      <form onSubmit={(e) => e.preventDefault()} className="space-y-4">
        <Field id="name" label="Full name" placeholder="Ada Lovelace" autoComplete="name" />
        <Field id="email" label="Email address" type="email" placeholder="you@company.com" autoComplete="email" />
        <Field id="password" label="Password" type="password" placeholder="Password" autoComplete="new-password" />
        <Field id="confirm" label="Confirm password" type="password" placeholder="Repeat password" autoComplete="new-password" />
        <label className="flex items-start gap-2 text-[13px] text-subtle">
          <input type="checkbox" disabled className="mt-0.5" />
          <span>I agree to the Terms and acknowledge the Privacy notice (not published yet).</span>
        </label>
        <Button variant="secondary" size="lg" className="w-full" disabled>Create account</Button>
        <UnavailableNote>
          Email sign-up is not available yet. Use GitHub; your account is created on first sign-in.
        </UnavailableNote>
      </form>
    </AuthShell>
  );
}
