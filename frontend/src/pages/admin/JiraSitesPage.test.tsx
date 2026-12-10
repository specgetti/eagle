import { describe, expect, it } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { JiraSite } from "../../api";
import { makeUser, mockFetch, renderApp } from "../../test/utils";

function isoDate(daysFromToday: number): string {
  const d = new Date();
  d.setDate(d.getDate() + daysFromToday);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function setup(initial: JiraSite[] = []) {
  let sites = initial;
  return mockFetch({
    "GET /auth/me": () => makeUser({ role: "admin" }),
    "GET /auth/config": () => ({ local_login_enabled: true, oidc_enabled: false }),
    "GET /jira-sites": () => sites,
    "POST /jira-sites": (call) => {
      const body = call.body as { url: string; email: string; token_expires_on: string | null };
      const site: JiraSite = {
        id: 1,
        url: "https://redhat.atlassian.net",
        email: body.email,
        token_expires_on: body.token_expires_on,
        created_at: "2026-12-10T00:00:00Z",
      };
      sites = [site];
      return { status: 201, body: site };
    },
    "POST /jira-sites/1/test": () => ({
      account: "Eagle Bot",
      api: "gateway",
      fields: { parent_link: "customfield_10600", acceptance_criteria: null },
      issue_key: "RHAIENG-123",
      issue_title: "Add widget support",
      issue_error: null,
    }),
  });
}

describe("JiraSitesPage", () => {
  it("shows the setup guide, adds a site, then tests it", async () => {
    const user = userEvent.setup();
    const { calls } = setup();
    renderApp("/admin/jira");

    expect(await screen.findByText("No Jira site")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Atlassian API tokens" })).toHaveAttribute(
      "href",
      "https://id.atlassian.com/manage-profile/security/api-tokens",
    );

    await user.click(screen.getByRole("button", { name: "Add Jira site" }));
    const dialog = await screen.findByRole("dialog");
    const save = within(dialog).getByRole("button", { name: "Save" });
    await user.type(within(dialog).getByLabelText(/Site URL/), "https://redhat.atlassian.net/jira");
    await user.type(within(dialog).getByLabelText(/Email/), "me@example.com");
    expect(save).toBeDisabled(); // a new site needs a token
    await user.type(within(dialog).getByLabelText(/API token/), "  secret-token ");
    await user.type(within(dialog).getByLabelText(/Token expires on/), "2027-06-30");
    await user.click(save);

    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.find((c) => c.path === "/jira-sites" && c.method === "POST")?.body).toEqual({
      url: "https://redhat.atlassian.net/jira",
      email: "me@example.com",
      token: "secret-token",
      token_expires_on: "2027-06-30",
    });

    // Saving a new site opens the connection test.
    const test = await screen.findByRole("dialog", { name: /Test https:\/\/redhat/ });
    await user.type(within(test).getByLabelText(/Issue to read/), "RHAIENG-123");
    await user.click(within(test).getByRole("button", { name: "Test" }));
    expect(await within(test).findByText("Connected as Eagle Bot")).toBeInTheDocument();
    expect(within(test).getByText(/Scoped token, used through api.atlassian.com/)).toBeInTheDocument();
    expect(within(test).getByText(/Acceptance Criteria field: not on this site/)).toBeInTheDocument();
    expect(within(test).getByText("Add widget support")).toBeInTheDocument();
    expect(calls.find((c) => c.path === "/jira-sites/1/test")?.body).toEqual({
      issue_key: "RHAIENG-123",
    });
  });

  it("warns about expired and soon-expiring tokens", async () => {
    setup([
      {
        id: 1,
        url: "https://a.atlassian.net",
        email: "a@example.com",
        token_expires_on: isoDate(-1),
        created_at: "2026-01-01T00:00:00Z",
      },
      {
        id: 2,
        url: "https://b.atlassian.net",
        email: "b@example.com",
        token_expires_on: isoDate(3),
        created_at: "2026-01-01T00:00:00Z",
      },
      {
        id: 3,
        url: "https://c.atlassian.net",
        email: "c@example.com",
        token_expires_on: isoDate(100),
        created_at: "2026-01-01T00:00:00Z",
      },
    ]);
    renderApp("/admin/jira");
    expect(
      await screen.findByText(/The API token for https:\/\/a.atlassian.net expired on/),
    ).toBeInTheDocument();
    expect(screen.getByText(/The API token for https:\/\/b.atlassian.net expires on/)).toBeInTheDocument();
    expect(screen.queryByText(/token for https:\/\/c.atlassian.net/)).not.toBeInTheDocument();
    expect(screen.getByText("expires in 3 days")).toBeInTheDocument();
  });
});
