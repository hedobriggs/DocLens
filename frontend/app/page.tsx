import { connection } from "next/server";
import LoginForm from "./login-form";
import { ssoEnabled } from "../lib/oidc";

export default async function Home({ searchParams }: PageProps<"/">) {
  await connection(); // sign-in options come from runtime settings
  const { error } = await searchParams;
  return <LoginForm sso={ssoEnabled()} ssoError={typeof error === "string" ? error : undefined} />;
}
