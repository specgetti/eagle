import { useState } from "react";
import {
  Alert,
  Card,
  CardBody,
  CardTitle,
  ExpandableSection,
  Flex,
  Label,
  List,
  ListItem,
} from "@patternfly/react-core";
import { Table, Tbody, Td, Th, Thead, Tr } from "@patternfly/react-table";
import ExternalLinkAltIcon from "@patternfly/react-icons/dist/esm/icons/external-link-alt-icon";
import { api, errorMessage, ReviewDetail } from "../api";
import { formatTokens, isActive } from "../utils";

/** The Jira issues linked to a review: what was asked for, what was fetched, and the text. */
export function JiraContextCard({ review }: { review: ReviewDetail }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState<string | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);

  const request = review.jira_request;
  const ctx = review.jira_context;
  if (!request) return null;

  const toggle = async (expanded: boolean) => {
    setOpen(expanded);
    if (!expanded || text !== undefined) return;
    try {
      setText((await api.jiraContext(review.id)).text);
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  const keys = request.refs.map((r) => r.key).join(", ");
  const depth =
    request.depth === "ancestors" ? "with their parent issues" : "without their parent issues";

  return (
    <Card style={{ marginBottom: 16 }} isCompact>
      <CardTitle>
        <Flex spaceItems={{ default: "spaceItemsSm" }} alignItems={{ default: "alignItemsCenter" }}>
          <span>Jira context</span>
          {ctx && (
            <Label isCompact color={ctx.issues.length ? "blue" : "grey"}>
              {ctx.issues.length} issue{ctx.issues.length === 1 ? "" : "s"},{" "}
              {formatTokens(ctx.chars)} characters
            </Label>
          )}
          {ctx?.truncated && (
            <Label isCompact color="orange">
              cut to fit
            </Label>
          )}
        </Flex>
      </CardTitle>
      <CardBody>
        <p style={{ marginBottom: 8 }}>
          Requested: {keys}, {depth}
          {request.comments ? ", and the latest comments" : ""}.
        </p>
        {!ctx && (
          <p>
            {isActive(review.status)
              ? "The issues are fetched when the review starts."
              : "No Jira context was recorded for this review."}
          </p>
        )}
        {ctx && ctx.warnings.length > 0 && (
          <Alert
            variant="warning"
            isInline
            title="Some Jira context could not be loaded"
            style={{ marginBottom: 12 }}
          >
            <List>
              {ctx.warnings.map((w, i) => (
                <ListItem key={i}>{w}</ListItem>
              ))}
            </List>
          </Alert>
        )}
        {ctx && ctx.issues.length > 0 && (
          <Table aria-label="Jira issues" variant="compact">
            <Thead>
              <Tr>
                <Th>Issue</Th>
                <Th>Title</Th>
                <Th>Type</Th>
                <Th>Status</Th>
                <Th>Why it is included</Th>
              </Tr>
            </Thead>
            <Tbody>
              {ctx.issues.map((i) => (
                <Tr key={i.key}>
                  <Td dataLabel="Issue">
                    <a href={i.url} target="_blank" rel="noreferrer noopener">
                      {i.key} <ExternalLinkAltIcon />
                    </a>
                  </Td>
                  <Td dataLabel="Title">{i.title ?? "-"}</Td>
                  <Td dataLabel="Type">{i.type ?? "-"}</Td>
                  <Td dataLabel="Status">{i.status ?? "-"}</Td>
                  <Td dataLabel="Why it is included">{i.relation}</Td>
                </Tr>
              ))}
            </Tbody>
          </Table>
        )}
        {ctx && ctx.chars > 0 && (
          <ExpandableSection
            toggleText={open ? "Hide the text given to the agent" : "Show the text given to the agent"}
            isExpanded={open}
            onToggle={(_e, expanded) => void toggle(expanded)}
            style={{ marginTop: 12 }}
          >
            {error ? (
              <Alert variant="danger" isInline title={error} />
            ) : text === undefined ? (
              "Loading..."
            ) : (
              <pre style={{ whiteSpace: "pre-wrap", maxHeight: 480, overflow: "auto" }}>
                {text ?? ""}
              </pre>
            )}
          </ExpandableSection>
        )}
      </CardBody>
    </Card>
  );
}
