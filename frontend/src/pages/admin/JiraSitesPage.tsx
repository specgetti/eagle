import { FormEvent, useEffect, useState } from "react";
import {
  Alert,
  Button,
  Card,
  CardBody,
  ExpandableSection,
  Form,
  FormGroup,
  FormHelperText,
  HelperText,
  HelperTextItem,
  Label,
  List,
  ListItem,
  Modal,
  ModalVariant,
  OrderType,
  PageSection,
  TextInput,
  Title,
  Toolbar,
  ToolbarContent,
  ToolbarItem,
} from "@patternfly/react-core";
import { ActionsColumn, Table, Tbody, Td, Th, Thead, Tr } from "@patternfly/react-table";
import { api, errorMessage, JiraSite, JiraSiteIn, JiraSiteTestResult } from "../../api";
import { ConfirmModal } from "../../components/ConfirmModal";
import { Empty, LoadError, Loading } from "../../components/States";
import { useAsync } from "../../hooks";
import { useToast } from "../../toast";
import { formatTime, tokenExpiry } from "../../utils";

export const API_TOKENS_URL = "https://id.atlassian.com/manage-profile/security/api-tokens";

const link = (href: string, text: string) => (
  <a href={href} target="_blank" rel="noreferrer noopener">
    {text}
  </a>
);

/** Step-by-step help for getting the URL, email and API token from Jira. */
export function JiraSetupGuide() {
  return (
    <List component="ol" type={OrderType.number}>
      <ListItem>
        <strong>Site URL:</strong> open Jira in your browser and copy the address. Eagle keeps only
        the part up to <code>.atlassian.net</code>, for example{" "}
        <code>https://redhat.atlassian.net</code>, so pasting a longer address is fine.
      </ListItem>
      <ListItem>
        <strong>Email:</strong> the email of the Atlassian account that owns the token. In Jira,
        click your avatar (top right), then <strong>Profile</strong>, to see it.
      </ListItem>
      <ListItem>
        <strong>API token:</strong> go to {link(API_TOKENS_URL, "Atlassian API tokens")} and click{" "}
        <strong>Create API token with scopes</strong>. Name it (e.g. <em>Eagle</em>), pick an
        expiry date, choose the <strong>Jira</strong> app, and select the read-only scopes{" "}
        <code>read:jira-work</code> and <code>read:jira-user</code>. Copy the token right away:
        Atlassian shows it only once. A token created with <strong>Create API token</strong>{" "}
        (without scopes) also works, but it can do anything your account can.
      </ListItem>
      <ListItem>
        <strong>Token expires on:</strong> enter the expiry date you picked, so Eagle can warn
        you two weeks before the token stops working.
      </ListItem>
      <ListItem>
        Save, then use <strong>Test</strong> with an issue key from a project you plan to link
        (e.g. <code>RHAIENG-123</code>), to check the account can see it.
      </ListItem>
    </List>
  );
}

function ExpiryLabel({ site }: { site: JiraSite }) {
  const { state, days } = tokenExpiry(site.token_expires_on);
  if (state === "unknown") return <>-</>;
  const date = site.token_expires_on;
  if (state === "expired") {
    return (
      <Label color="red" isCompact>
        expired {date}
      </Label>
    );
  }
  if (state === "soon") {
    return (
      <Label color="orange" isCompact>
        {days === 0 ? "expires today" : `expires in ${days} day${days === 1 ? "" : "s"}`}
      </Label>
    );
  }
  return <>{date}</>;
}

function SiteModal({
  isOpen,
  site,
  onClose,
  onSaved,
}: {
  isOpen: boolean;
  site: JiraSite | null;
  onClose: () => void;
  onSaved: (s: JiraSite) => void;
}) {
  const [url, setUrl] = useState("");
  const [email, setEmail] = useState("");
  const [token, setToken] = useState("");
  const [expires, setExpires] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!isOpen) return;
    setUrl(site?.url ?? "");
    setEmail(site?.email ?? "");
    setToken("");
    setExpires(site?.token_expires_on ?? "");
    setError(null);
  }, [isOpen, site]);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    // token: null keeps the stored token when editing.
    const body: JiraSiteIn = {
      url: url.trim(),
      email: email.trim(),
      token: token.trim() || null,
      token_expires_on: expires || null,
    };
    try {
      onSaved(site ? await api.updateJiraSite(site.id, body) : await api.createJiraSite(body));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const complete = url.trim() && email.trim() && (site || token.trim());

  return (
    <Modal
      variant={ModalVariant.medium}
      title={site ? `Edit ${site.url}` : "Add Jira site"}
      isOpen={isOpen}
      onClose={onClose}
      actions={[
        <Button
          key="save"
          type="submit"
          form="jira-site-form"
          isLoading={busy}
          isDisabled={busy || !complete}
        >
          Save
        </Button>,
        <Button key="cancel" variant="link" onClick={onClose}>
          Cancel
        </Button>,
      ]}
    >
      <ExpandableSection toggleText="How to get these values" isIndented>
        <JiraSetupGuide />
      </ExpandableSection>
      <Form id="jira-site-form" onSubmit={submit} style={{ marginTop: 16 }}>
        {error && <Alert variant="danger" isInline title={error} />}
        <FormGroup label="Site URL" isRequired fieldId="jira-url">
          <TextInput
            id="jira-url"
            isRequired
            value={url}
            placeholder="https://redhat.atlassian.net"
            onChange={(_e, v) => setUrl(v)}
          />
          <FormHelperText>
            <HelperText>
              <HelperTextItem>
                The address of your Jira site. Any Jira page address works; Eagle keeps only the
                site part.
              </HelperTextItem>
            </HelperText>
          </FormHelperText>
        </FormGroup>
        <FormGroup label="Email" isRequired fieldId="jira-email">
          <TextInput
            id="jira-email"
            type="email"
            isRequired
            value={email}
            placeholder="you@example.com"
            onChange={(_e, v) => setEmail(v)}
          />
          <FormHelperText>
            <HelperText>
              <HelperTextItem>
                The Atlassian account the token belongs to (Jira: your avatar, then Profile).
              </HelperTextItem>
            </HelperText>
          </FormHelperText>
        </FormGroup>
        <FormGroup label="API token" isRequired={!site} fieldId="jira-token">
          <TextInput
            id="jira-token"
            type="password"
            autoComplete="new-password"
            value={token}
            placeholder={site ? "Stored. Leave blank to keep." : "Paste the API token"}
            onChange={(_e, v) => setToken(v)}
          />
          <FormHelperText>
            <HelperText>
              <HelperTextItem>
                Create one at {link(API_TOKENS_URL, "id.atlassian.com")}. Read-only scopes{" "}
                <code>read:jira-work</code> and <code>read:jira-user</code> are enough. Stored
                encrypted and never shown again.
              </HelperTextItem>
            </HelperText>
          </FormHelperText>
        </FormGroup>
        <FormGroup label="Token expires on" fieldId="jira-expires">
          <TextInput
            id="jira-expires"
            type="date"
            value={expires}
            onChange={(_e, v) => setExpires(v)}
          />
          <FormHelperText>
            <HelperText>
              <HelperTextItem>
                Optional. The expiry you picked when creating the token; Eagle warns 14 days
                before.
              </HelperTextItem>
            </HelperText>
          </FormHelperText>
        </FormGroup>
      </Form>
    </Modal>
  );
}

const FIELD_LABELS: Record<string, string> = {
  parent_link: "Parent Link",
  acceptance_criteria: "Acceptance Criteria",
};

function TestModal({ site, onClose }: { site: JiraSite | null; onClose: () => void }) {
  const [issue, setIssue] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<JiraSiteTestResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setIssue("");
    setResult(null);
    setError(null);
  }, [site]);

  const run = async (e: FormEvent) => {
    e.preventDefault();
    if (!site) return;
    setBusy(true);
    setResult(null);
    setError(null);
    try {
      setResult(await api.testJiraSite(site.id, issue.trim() || null));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      variant={ModalVariant.small}
      title={`Test ${site?.url ?? ""}`}
      isOpen={!!site}
      onClose={onClose}
      actions={[
        <Button key="run" type="submit" form="jira-test-form" isLoading={busy} isDisabled={busy}>
          Test
        </Button>,
        <Button key="close" variant="link" onClick={onClose}>
          Close
        </Button>,
      ]}
    >
      <Form id="jira-test-form" onSubmit={run}>
        <FormGroup label="Issue to read (optional)" fieldId="jira-test-issue">
          <TextInput
            id="jira-test-issue"
            value={issue}
            placeholder="RHAIENG-123 or an issue URL"
            onChange={(_e, v) => setIssue(v)}
          />
          <FormHelperText>
            <HelperText>
              <HelperTextItem>
                Checks that the account can see the projects you will link to.
              </HelperTextItem>
            </HelperText>
          </FormHelperText>
        </FormGroup>
        {error && <Alert variant="danger" isInline title="Connection failed">{error}</Alert>}
        {result && (
          <Alert variant="success" isInline title={`Connected as ${result.account}`}>
            <List isPlain>
              <ListItem>
                {result.api === "gateway"
                  ? "Scoped token, used through api.atlassian.com."
                  : "Token works with the site URL."}
              </ListItem>
              {Object.entries(result.fields).map(([key, id]) => (
                <ListItem key={key}>
                  {FIELD_LABELS[key] ?? key} field: {id ? <code>{id}</code> : "not on this site"}
                </ListItem>
              ))}
            </List>
          </Alert>
        )}
        {result?.issue_key &&
          (result.issue_error ? (
            <Alert variant="warning" isInline title={`Could not read ${result.issue_key}`}>
              {result.issue_error}
            </Alert>
          ) : (
            <Alert variant="success" isInline title={`Read ${result.issue_key}`}>
              {result.issue_title}
            </Alert>
          ))}
      </Form>
    </Modal>
  );
}

export function JiraSitesPage() {
  const toast = useToast();
  const sites = useAsync(() => api.listJiraSites(), []);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<JiraSite | null>(null);
  const [testing, setTesting] = useState<JiraSite | null>(null);
  const [deleting, setDeleting] = useState<JiraSite | null>(null);
  const rows = sites.data ?? [];
  const expiring = rows.filter((s) =>
    ["expired", "soon"].includes(tokenExpiry(s.token_expires_on).state),
  );

  return (
    <PageSection>
      <Title headingLevel="h1" size="xl" style={{ marginBottom: 8 }}>
        Jira
      </Title>
      <p style={{ marginBottom: 16 }}>
        Reviewers can link Jira issues to a review. Eagle reads them with the account below and
        gives the agent their description, acceptance criteria and parent issues as context. The
        token stays in Eagle; the agent never sees it.
      </p>
      {expiring.map((s) => (
        <Alert
          key={s.id}
          variant={tokenExpiry(s.token_expires_on).state === "expired" ? "danger" : "warning"}
          isInline
          title={
            tokenExpiry(s.token_expires_on).state === "expired"
              ? `The API token for ${s.url} expired on ${s.token_expires_on}`
              : `The API token for ${s.url} expires on ${s.token_expires_on}`
          }
          style={{ marginBottom: 16 }}
        >
          Create a new token and save it with Edit, or reviews will run without Jira context.
        </Alert>
      ))}
      <Card>
        <CardBody>
          <Toolbar>
            <ToolbarContent>
              <ToolbarItem>
                <Button
                  onClick={() => {
                    setEditing(null);
                    setModalOpen(true);
                  }}
                >
                  Add Jira site
                </Button>
              </ToolbarItem>
            </ToolbarContent>
          </Toolbar>
          {sites.error && <LoadError message={sites.error} onRetry={() => void sites.reload()} />}
          {sites.loading && !sites.data ? (
            <Loading />
          ) : rows.length === 0 ? (
            <>
              <Empty
                title="No Jira site"
                body="Add your Jira site, an account email and an API token to link issues to reviews."
              />
              <Title headingLevel="h2" size="md" style={{ margin: "16px 0 8px" }}>
                Setting up
              </Title>
              <JiraSetupGuide />
            </>
          ) : (
            <Table aria-label="Jira sites" variant="compact">
              <Thead>
                <Tr>
                  <Th>Site</Th>
                  <Th>Account</Th>
                  <Th>Token expires</Th>
                  <Th>Added</Th>
                  <Th screenReaderText="Actions" />
                </Tr>
              </Thead>
              <Tbody>
                {rows.map((s) => (
                  <Tr key={s.id}>
                    <Td dataLabel="Site">
                      <a href={s.url} target="_blank" rel="noreferrer noopener">
                        {s.url}
                      </a>
                    </Td>
                    <Td dataLabel="Account">{s.email}</Td>
                    <Td dataLabel="Token expires">
                      <ExpiryLabel site={s} />
                    </Td>
                    <Td dataLabel="Added">{formatTime(s.created_at)}</Td>
                    <Td isActionCell>
                      <ActionsColumn
                        items={[
                          { title: "Test", onClick: () => setTesting(s) },
                          {
                            title: "Edit",
                            onClick: () => {
                              setEditing(s);
                              setModalOpen(true);
                            },
                          },
                          { isSeparator: true },
                          { title: "Delete", onClick: () => setDeleting(s) },
                        ]}
                      />
                    </Td>
                  </Tr>
                ))}
              </Tbody>
            </Table>
          )}
        </CardBody>
      </Card>
      <SiteModal
        isOpen={modalOpen}
        site={editing}
        onClose={() => setModalOpen(false)}
        onSaved={(saved) => {
          setModalOpen(false);
          const list = sites.data ?? [];
          const isNew = !list.some((x) => x.id === saved.id);
          sites.setData(isNew ? [...list, saved] : list.map((x) => (x.id === saved.id ? saved : x)));
          toast.success(`Saved ${saved.url}`);
          if (isNew) setTesting(saved);
        }}
      />
      <TestModal site={testing} onClose={() => setTesting(null)} />
      <ConfirmModal
        title="Delete Jira site?"
        isOpen={!!deleting}
        onClose={() => setDeleting(null)}
        onConfirm={async () => {
          if (!deleting) return;
          await api.deleteJiraSite(deleting.id);
          sites.setData((sites.data ?? []).filter((x) => x.id !== deleting.id));
          toast.success(`Deleted ${deleting.url}`);
        }}
      >
        <strong>{deleting?.url}</strong> and its token will be removed. Reviews that link its
        issues will run without Jira context.
      </ConfirmModal>
    </PageSection>
  );
}
