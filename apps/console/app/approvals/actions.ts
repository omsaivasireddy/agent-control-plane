"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";

import { decideAction, describeError } from "@/lib/api";

const DIGEST = /^[0-9a-f]{64}$/;

function back(params: Record<string, string>): never {
  redirect(`/approvals?${new URLSearchParams(params).toString()}`);
}

export async function decide(formData: FormData): Promise<void> {
  const actionId = String(formData.get("action_id") ?? "");
  const digest = String(formData.get("args_digest") ?? "");
  const decision = String(formData.get("decision") ?? "");
  const note = String(formData.get("note") ?? "").trim().slice(0, 2000);

  if (!actionId) {
    back({ error: "The form did not carry an action id." });
  }
  if (decision !== "approve" && decision !== "reject") {
    back({ error: "Unknown decision." });
  }
  if (!DIGEST.test(digest)) {
    back({ error: "The arguments digest was missing or malformed." });
  }

  try {
    await decideAction(actionId, decision, digest, note || undefined);
  } catch (error) {
    back({ error: describeError(error) });
  }

  revalidatePath("/approvals");
  revalidatePath("/");
  back({ ok: decision === "approve" ? "approved" : "rejected" });
}
