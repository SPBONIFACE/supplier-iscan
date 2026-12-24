import { useTranslation } from "react-i18next";
import { Navigate, Outlet, Route, Routes, useLocation } from "react-router";
import { useAuth } from "./auth/AuthContext";
import {
  ACCOUNT_RULES_PATH,
  ACTIVATION_PATH,
  CRAWLER_CONTACT_PATH,
  gateUrl,
  homePath,
  LEGAL_DOCUMENT_PATHS,
  LOGIN_PATH,
  loginUrl,
  ORGANISATION_PATH,
  requiredGate,
  safeNext,
} from "./auth/paths";
import { Layout } from "./components/Layout";
import { LoadingIndicator } from "./components/ui";
import { AccountRulesPage } from "./pages/AccountRulesPage";
import { ActivationPage } from "./pages/ActivationPage";
import { ComparisonPage } from "./pages/ComparisonPage";
import { CrawlerContactPage } from "./pages/CrawlerContactPage";
import { DemoCardPanel, DemoComparisonPage, DemoLandingPage, DemoShell } from "./pages/DemoPages";
import { IdentityChatPage } from "./pages/IdentityChatPage";
import { InvitationPage } from "./pages/InvitationPage";
import { LegalDocumentPage } from "./pages/LegalDocumentPage";
import { LoginPage } from "./pages/LoginPage";
import { NewProfilePage } from "./pages/NewProfilePage";
import { OrganisationPage } from "./pages/OrganisationPage";
import { RunPage } from "./pages/RunPage";
import { NotFoundPage, Placeholder } from "./pages/Simple";
import { SupplierCardPage, WorkspaceShell } from "./pages/SupplierCardPanel";

/**
 * Protected routes: nothing is rendered for a signed-out user, who is sent to login and back. A
 * member who must first activate the organisation, renew its acceptance or accept the account-use
 * rules (#41) is sent to that screen, and reaches the page asked for afterwards.
 */
function RequireAuth() {
  const { user, status, signedOutOnPurpose } = useAuth();
  const location = useLocation();
  if (status === "loading") return <LoadingIndicator />;
  if (!user) {
    const target = signedOutOnPurpose
      ? LOGIN_PATH
      : loginUrl(`${location.pathname}${location.search}`);
    return <Navigate to={target} replace />;
  }
  const gate = requiredGate(user);
  // "Data and access" stays reachable while an acceptance is pending (#43): a member can always
  // request deletion of the organisation's data.
  if (gate && location.pathname !== gate && location.pathname !== ORGANISATION_PATH) {
    const onGate =
      location.pathname === ACTIVATION_PATH || location.pathname === ACCOUNT_RULES_PATH;
    // From one gate to the next (activation, then the rules), the page asked for is carried over.
    const target = onGate
      ? (safeNext(new URLSearchParams(location.search).get("next")) ?? "/")
      : `${location.pathname}${location.search}`;
    return <Navigate to={gateUrl(gate, target)} replace />;
  }
  return <Outlet />;
}

function Home() {
  const { user } = useAuth();
  return user ? <Navigate to={homePath(user)} replace /> : null;
}

function AdminArea() {
  const { user } = useAuth();
  if (user?.role !== "admin") return <NotFoundPage />;
  return <Placeholder titleKey="titles.admin" bodyKey="placeholder.admin" />;
}

export function App() {
  useTranslation(); // re-render the tree when the language changes
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/invitations" element={<InvitationPage />} />
        {/* The old link format: shown as not valid, the API is not called. */}
        <Route path="/invitations/*" element={<InvitationPage legacy />} />
        {/* The public demo (#50): no sign-in, read-only. */}
        <Route path="/demo" element={<DemoLandingPage />} />
        <Route path="/demo/profiles" element={<DemoShell />}>
          <Route path=":profileId" element={<DemoCardPanel />} />
        </Route>
        <Route path="/demo/compare" element={<DemoComparisonPage />} />
        {/* Public information pages (#238): no sign-in, reachable from every page's footer. */}
        <Route path={CRAWLER_CONTACT_PATH} element={<CrawlerContactPage />} />
        <Route
          path={LEGAL_DOCUMENT_PATHS.privacy_notice}
          element={<LegalDocumentPage key="privacy_notice" kind="privacy_notice" />}
        />
        <Route
          path={LEGAL_DOCUMENT_PATHS.legal_notices}
          element={<LegalDocumentPage key="legal_notices" kind="legal_notices" />}
        />
        <Route element={<RequireAuth />}>
          <Route path="/" element={<Home />} />
          <Route path={ACTIVATION_PATH} element={<ActivationPage />} />
          <Route path={ACCOUNT_RULES_PATH} element={<AccountRulesPage />} />
          <Route path={ORGANISATION_PATH} element={<OrganisationPage />} />
          {/* Placeholders: #38 comparison, #48 admin. */}
          <Route element={<WorkspaceShell />}>
            <Route path="/workspace" element={null} />
          </Route>
          <Route path="/profiles/:profileId" element={<SupplierCardPage />} />
          <Route path="/profiles/new" element={<NewProfilePage />} />
          <Route path="/profiles/new/:sessionId" element={<IdentityChatPage />} />
          <Route path="/profiles/:profileId/run" element={<RunPage />} />
          <Route path="/compare" element={<ComparisonPage />} />
          <Route path="/admin" element={<AdminArea />} />
        </Route>
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}
