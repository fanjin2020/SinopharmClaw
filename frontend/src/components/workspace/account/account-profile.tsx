"use client";

import { LogOutIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { getCsrfHeaders } from "@/core/api/fetcher";
import { gatewaySameOriginFetch } from "@/core/api/gateway-request";
import { useAuth } from "@/core/auth/AuthProvider";
import { parseAuthError } from "@/core/auth/types";
import { useI18n } from "@/core/i18n/hooks";
import { isStaticWebsiteOnly } from "@/core/static-mode";

import { WorkspaceSectionFrame } from "../workspace-section-frame";

import { MyRequests } from "./my-requests";

export function AccountProfile() {
  const { user, logout } = useAuth();
  const { t } = useI18n();
  const isSsoUser = Boolean(user?.oauth_provider);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [requestsOpen, setRequestsOpen] = useState(false);
  if (!user || isStaticWebsiteOnly()) return null;
  const text = t.account;

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setMessage("");

    if (newPassword !== confirmPassword) {
      setError(text.passwordMismatch);
      return;
    }
    if (newPassword.length < 8) {
      setError(text.passwordTooShort);
      return;
    }

    setLoading(true);
    try {
      const res = await gatewaySameOriginFetch("/api/v1/auth/change-password", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...getCsrfHeaders(),
        },
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      });

      if (!res.ok) {
        const data = await res.json();
        const authError = parseAuthError(data);
        setError(authError.message);
        return;
      }

      setMessage(text.passwordChangedSuccess);
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
    } catch {
      setError(text.networkError);
    } finally {
      setLoading(false);
    }
  };

  return (
    <WorkspaceSectionFrame title={text.title}>
      <div className="size-full overflow-y-auto">
        <div className="mx-auto max-w-3xl space-y-6 p-4 sm:p-6">
          <Card>
            <CardHeader>
              <CardTitle>{text.profileTitle}</CardTitle>
            </CardHeader>
            <CardContent>
              <dl className="grid grid-cols-[max-content_minmax(0,1fr)] items-center gap-4 text-sm">
                <dt className="text-muted-foreground">{text.email}</dt>
                <dd className="font-medium wrap-break-word">{user.email}</dd>
                <dt className="text-muted-foreground">{text.role}</dt>
                <dd className="font-medium capitalize">{user.system_role}</dd>
                {isSsoUser && (
                  <>
                    <dt className="text-muted-foreground">
                      {text.ssoProvider}
                    </dt>
                    <dd className="font-medium capitalize">
                      {user.oauth_provider}
                    </dd>
                  </>
                )}
              </dl>
            </CardContent>
          </Card>

          <Card>
            <CardContent>
              <details
                onToggle={(event) => setRequestsOpen(event.currentTarget.open)}
              >
                <summary className="cursor-pointer font-medium">
                  权限申请与进度
                </summary>
                {requestsOpen && <MyRequests key={user.id} viewer={user.id} />}
              </details>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>{text.changePasswordTitle}</CardTitle>
              <CardDescription>
                {isSsoUser
                  ? text.ssoPasswordDescription
                  : text.changePasswordDescription}
              </CardDescription>
            </CardHeader>
            <CardContent>
              {isSsoUser ? (
                <p className="text-muted-foreground text-sm">
                  {text.ssoPasswordMessage.replace(
                    "{provider}",
                    user.oauth_provider ?? "",
                  )}
                </p>
              ) : (
                <form
                  onSubmit={handleChangePassword}
                  className="max-w-sm space-y-3"
                >
                  <Input
                    type="password"
                    placeholder={text.currentPassword}
                    aria-label={text.currentPassword}
                    autoComplete="current-password"
                    value={currentPassword}
                    onChange={(e) => setCurrentPassword(e.target.value)}
                    required
                  />
                  <Input
                    type="password"
                    placeholder={text.newPassword}
                    aria-label={text.newPassword}
                    autoComplete="new-password"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}
                    required
                    minLength={8}
                  />
                  <Input
                    type="password"
                    placeholder={text.confirmNewPassword}
                    aria-label={text.confirmNewPassword}
                    autoComplete="new-password"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                    required
                    minLength={8}
                  />
                  {error && (
                    <p role="alert" className="text-destructive text-sm">
                      {error}
                    </p>
                  )}
                  {message && (
                    <p role="status" className="text-sm text-green-600">
                      {message}
                    </p>
                  )}
                  <Button
                    type="submit"
                    variant="outline"
                    size="sm"
                    disabled={loading}
                  >
                    {loading ? text.updating : text.updatePassword}
                  </Button>
                </form>
              )}
            </CardContent>
          </Card>

          <Button
            variant="destructive"
            size="sm"
            onClick={logout}
            className="gap-2"
          >
            <LogOutIcon className="size-4" />
            {text.signOut}
          </Button>
        </div>
      </div>
    </WorkspaceSectionFrame>
  );
}
