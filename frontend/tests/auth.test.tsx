import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { renderToString } from "react-dom/server";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

const me = vi.fn();
const login = vi.fn();
const logout = vi.fn();
const replace = vi.fn();

vi.mock("@/lib/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/client")>();
  return {
    api: {
      auth: {
        me: (...a: unknown[]) => me(...a),
        login: (...a: unknown[]) => login(...a),
        logout: (...a: unknown[]) => logout(...a),
      },
    },
    ApiError: actual.ApiError,
  };
});

let pathname = "/prepare";
let search = "";
vi.mock("next/navigation", () => ({
  usePathname: () => pathname,
  useRouter: () => ({ push: vi.fn(), replace }),
  useSearchParams: () => new URLSearchParams(search),
}));

import { ApiError } from "@/lib/api/client";
import { AuthProvider } from "@/components/auth/AuthProvider";
import { AccountMenu } from "@/components/auth/AccountMenu";
import { RouteGuard } from "@/components/auth/RouteGuard";
import { SignInForm } from "@/components/auth/SignInForm";

const SESSION_ACCOUNT = {
  user_id: 1, email: "user@example.com", display_name: null,
  platform_role: "user", tier: "basic", status: "active",
  email_verified: true, providers: ["password"], auth_method: "session",
  capabilities: [],
};

function unauthorized() {
  return new ApiError({ kind: "validation", status: 401, code: "unauthorized", message: "Authentication required." });
}

afterEach(() => {
  vi.clearAllMocks();
  pathname = "/prepare";
  search = "";
  window.history.replaceState({}, "", "/");
});

describe("AccountMenu", () => {
  it("opens an account menu exposing Account, Settings and Sign out for a real session", async () => {
    me.mockResolvedValue(SESSION_ACCOUNT);
    render(<AuthProvider><AccountMenu /></AuthProvider>);
    // The header control is now an accessible avatar button that opens a menu
    // (P10B Wave 1: Settings is reachable here, not only via Progress → Manage).
    const trigger = await screen.findByRole("button", { name: "Your account" });
    await userEvent.click(trigger);
    expect(screen.getByRole("menuitem", { name: "Your account" })).toHaveAttribute("href", "/account");
    expect(screen.getByRole("menuitem", { name: "Settings" })).toHaveAttribute("href", "/settings");
    expect(screen.getByRole("menuitem", { name: "Sign out" })).toBeInTheDocument();
  });

  it("shows Sign in when unauthenticated", async () => {
    me.mockRejectedValue(unauthorized());
    render(<AuthProvider><AccountMenu /></AuthProvider>);
    await waitFor(() =>
      expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/sign-in"),
    );
  });
});

describe("RouteGuard", () => {
  it("redirects an unauthenticated visitor away from a protected route", async () => {
    pathname = "/progress";
    me.mockRejectedValue(unauthorized());
    render(
      <AuthProvider>
        <RouteGuard><p>secret content</p></RouteGuard>
      </AuthProvider>,
    );
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/sign-in?next=%2Fprogress"));
    expect(screen.queryByText("secret content")).not.toBeInTheDocument();
  });

  it("rejects an external next target for an already authenticated user", async () => {
    pathname = "/sign-in";
    window.history.replaceState({}, "", "/sign-in?next=%2F%2Fevil.test");
    me.mockResolvedValue(SESSION_ACCOUNT);
    render(<AuthProvider><RouteGuard><p>child</p></RouteGuard></AuthProvider>);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/app"));
    expect(replace).not.toHaveBeenCalledWith("//evil.test");
  });

  it("renders protected content for an authenticated session", async () => {
    pathname = "/progress";
    me.mockResolvedValue(SESSION_ACCOUNT);
    render(
      <AuthProvider>
        <RouteGuard><p>secret content</p></RouteGuard>
      </AuthProvider>,
    );
    await waitFor(() => expect(screen.getByText("secret content")).toBeInTheDocument());
    expect(replace).not.toHaveBeenCalled();
  });

  it("renders a public route without a session", async () => {
    pathname = "/";
    me.mockRejectedValue(unauthorized());
    render(
      <AuthProvider>
        <RouteGuard><p>home content</p></RouteGuard>
      </AuthProvider>,
    );
    await waitFor(() => expect(screen.getByText("home content")).toBeInTheDocument());
    expect(replace).not.toHaveBeenCalled();
  });
});

describe("SignInForm", () => {
  it("does not server-render editable fields or a native submission target", () => {
    const root = document.createElement("div");
    root.innerHTML = renderToString(<AuthProvider><SignInForm /></AuthProvider>);
    expect(root.querySelector("form, input, button[type=submit]")).toBeNull();
    expect(root.querySelector('[role="status"]')).not.toBeNull();
  });

  it("focuses the first invalid field without attempting authentication", async () => {
    me.mockRejectedValue(unauthorized());
    login.mockRejectedValue(unauthorized());
    render(<AuthProvider><SignInForm /></AuthProvider>);
    const button = screen.getByRole("button", { name: "Sign in" });
    const email = screen.getByLabelText("Email");
    await userEvent.click(button);
    expect(login).not.toHaveBeenCalled();
    expect(email).toHaveFocus();
    expect(screen.getByRole("alert")).toBeVisible();
    await userEvent.type(email, SESSION_ACCOUNT.email);
    await userEvent.click(button);
    expect(screen.getByLabelText("Password")).toHaveFocus();
    expect(login).not.toHaveBeenCalled();
  });

  it("uses live autofilled values across an independent identity update without input events", async () => {
    let finish!: () => void;
    me.mockReturnValueOnce(new Promise((_, reject) => { finish = () => reject(unauthorized()); }))
      .mockResolvedValue(SESSION_ACCOUNT);
    login.mockResolvedValue({});
    render(<AuthProvider><SignInForm /></AuthProvider>);
    const email = screen.getByLabelText<HTMLInputElement>("Email");
    const password = screen.getByLabelText<HTMLInputElement>("Password");
    expect(email).toHaveAttribute("autocomplete", "email");
    expect(password).toHaveAttribute("autocomplete", "current-password");
    const value = crypto.randomUUID();
    email.value = SESSION_ACCOUNT.email;
    password.value = value;
    password.focus();
    await act(async () => finish());
    expect(password).toHaveFocus();
    expect(email.value === SESSION_ACCOUNT.email && password.value === value).toBe(true);
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(replace).toHaveBeenCalledTimes(1));
    expect(login).toHaveBeenCalledTimes(1);
    const sent = login.mock.calls[0][0];
    expect(sent.email === SESSION_ACCOUNT.email && sent.password === value).toBe(true);
  });

  it("locks immediately through refresh and permits a deliberate retry only after refusal", async () => {
    let refuse!: () => void;
    let refresh!: () => void;
    me.mockRejectedValueOnce(unauthorized()).mockReturnValueOnce(
      new Promise((resolve) => { refresh = () => resolve(SESSION_ACCOUNT); }),
    );
    login.mockReturnValueOnce(new Promise((_, reject) => { refuse = () => reject(unauthorized()); }))
      .mockResolvedValue({});
    render(<AuthProvider><SignInForm /></AuthProvider>);
    const password = screen.getByLabelText<HTMLInputElement>("Password");
    const form = password.form!;
    await userEvent.type(screen.getByLabelText("Email"), SESSION_ACCOUNT.email);
    await userEvent.type(password, crypto.randomUUID());
    act(() => { fireEvent.submit(form); fireEvent.submit(form); });
    expect(login).toHaveBeenCalledTimes(1);
    await act(async () => refuse());
    expect(screen.getByRole("alert")).toBeVisible();
    expect(password).toHaveFocus();
    await userEvent.keyboard("{Enter}{Enter}");
    expect(me).toHaveBeenCalledTimes(2);
    fireEvent.submit(form);
    expect(login).toHaveBeenCalledTimes(2);
    expect(replace).not.toHaveBeenCalled();
    await act(async () => refresh());
    expect(replace).toHaveBeenCalledTimes(1);
  });

  for (const submit of ["Enter", "button"]) {
    it.each([
      ["ASCII", (id: string) => id],
      ["plus-tagged", (id: string) => id + "+tag"],
      ["Unicode", (id: string) => "é" + id],
      ["quoted", (id: string) => `"${id}"`],
    ] as const)(`submits a supported %s identifier unchanged by ${submit} through refusal and recovery`, async (_, local) => {
      const address = local(crypto.randomUUID()) + "@example.invalid";
      me.mockRejectedValueOnce(unauthorized()).mockResolvedValue({ ...SESSION_ACCOUNT, email: address });
      login.mockRejectedValue(unauthorized());
      render(<AuthProvider><SignInForm /></AuthProvider>);
      const email = screen.getByLabelText<HTMLInputElement>("Email");
      const password = screen.getByLabelText<HTMLInputElement>("Password");
      const button = screen.getByRole("button", { name: "Sign in" });
      await userEvent.type(email, address);
      for (const attempt of [1, 2]) {
        const value = crypto.randomUUID();
        await userEvent.clear(password);
        await userEvent.type(password, value);
        expect(email.value === address && password.value === value).toBe(true);
        if (submit === "Enter") await userEvent.keyboard("{Enter}");
        else await userEvent.click(button);
        expect(login.mock.calls.length).toBe(attempt);
        const sent = login.mock.calls[attempt - 1][0];
        expect(sent.email === address && sent.password === value).toBe(true);
        if (attempt === 1) {
          expect(await screen.findByRole("alert")).toBeVisible();
          expect(button).toBeEnabled();
          expect(replace).not.toHaveBeenCalled();
          login.mockResolvedValue({});
        }
      }
      await waitFor(() => expect(replace).toHaveBeenCalledTimes(1));
    });
  }

  it("focuses only the missing field even when the browser disagrees with the identifier", async () => {
    me.mockRejectedValue(unauthorized());
    render(<AuthProvider><SignInForm /></AuthProvider>);
    const email = screen.getByLabelText("Email");
    const password = screen.getByLabelText("Password");
    const button = screen.getByRole("button", { name: "Sign in" });
    await userEvent.type(password, crypto.randomUUID());
    await userEvent.click(button);
    expect(email).toHaveFocus();
    await userEvent.type(email, "é" + crypto.randomUUID() + "@example.invalid");
    await userEvent.clear(password);
    await userEvent.click(button);
    expect(password).toHaveFocus();
    expect(screen.getByRole("alert")).toBeVisible();
    expect(login).not.toHaveBeenCalled();
  });

  it("submits credentials and refreshes on success", async () => {
    me.mockResolvedValue(SESSION_ACCOUNT);
    login.mockResolvedValue({ message: "Signed in." });
    render(<AuthProvider><SignInForm /></AuthProvider>);
    await userEvent.type(screen.getByLabelText("Email"), "user@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "correcthorsebattery");
    await userEvent.click(screen.getByRole("button", { name: /sign in/i }));
    await waitFor(() =>
      expect(login).toHaveBeenCalledWith({ email: "user@example.com", password: "correcthorsebattery" }),
    );
  });

  it.each([["%2F%2Fevil.test", "/app"], ["%2Fprepare%3Ftab%3Done%23focus", "/prepare?tab=one#focus"]])(
    "validates the sign-in return destination %s", async (next, expected) => {
      search = `next=${next}`;
      me.mockResolvedValue(SESSION_ACCOUNT);
      login.mockResolvedValue({ message: "Signed in." });
      render(<AuthProvider><SignInForm /></AuthProvider>);
      await userEvent.type(screen.getByLabelText("Email"), "user@example.com");
      await userEvent.type(screen.getByLabelText("Password"), "synthetic-password");
      await userEvent.click(screen.getByRole("button", { name: /sign in/i }));
      await waitFor(() => expect(replace).toHaveBeenCalledWith(expected));
    },
  );

  it("shows a generic error message on failed sign-in", async () => {
    me.mockRejectedValue(unauthorized());
    login.mockRejectedValue(
      new ApiError({ kind: "validation", status: 401, code: "unauthorized", message: "Incorrect email or password." }),
    );
    render(<AuthProvider><SignInForm /></AuthProvider>);
    await userEvent.type(screen.getByLabelText("Email"), "user@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "wrong-password-1");
    await userEvent.click(screen.getByRole("button", { name: /sign in/i }));
    await waitFor(() =>
      expect(screen.getByText("Incorrect email or password.")).toBeInTheDocument(),
    );
  });
});
