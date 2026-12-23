import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Link, NavLink, Outlet, useLocation } from "react-router";
import { useAuth } from "../auth/AuthContext";
import {
  CRAWLER_CONTACT_PATH,
  LEGAL_DOCUMENT_PATHS,
  ORGANISATION_PATH,
  requiredGate,
} from "../auth/paths";
import { LANGUAGES, type Language, setLanguage } from "../i18n";
import { Button, MessageBanner } from "./ui";

const NAMES: Record<Language, string> = { en: "English", fr: "Français" };

function LanguageSwitcher() {
  const { t, i18n } = useTranslation();
  return (
    <fieldset className="lang" aria-label={t("nav.language")}>
      {LANGUAGES.map((language, index) => (
        <span key={language}>
          {index > 0 ? " · " : null}
          <button
            type="button"
            className="link"
            lang={language}
            aria-current={i18n.language === language ? "true" : undefined}
            aria-label={t("nav.switchTo", { language: NAMES[language], lng: language })}
            onClick={() => void setLanguage(language)}
          >
            {language.toUpperCase()}
          </button>
        </span>
      ))}
    </fieldset>
  );
}

/** Top bar, skip link, content area and legal footer shared by every screen (approved layout, mock-ups #4 and #7; footer #238). */
export function Layout() {
  const { t } = useTranslation();
  const { user: signedIn, signOut, signOutFailed } = useAuth();
  // Before activation and before the account-use rules are accepted, the top bar has no workspace
  // navigation (mock-ups 07-account-rules, 07-activation-documents); the screen offers sign-out.
  const user = signedIn && requiredGate(signedIn) === null ? signedIn : null;
  // While an acceptance is pending, "Data and access" stays reachable (#43). On that page only, the top
  // bar shows its own entry, the email and sign-out; the gate screens keep their approved top bar.
  const { pathname } = useLocation();
  const gated = signedIn && !user && pathname === ORGANISATION_PATH ? signedIn : null;
  const shown = user ?? gated;
  const main = useRef<HTMLElement>(null);
  const first = useRef(true);

  // After a navigation, keyboard and screen-reader users start at the new content.
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    main.current?.focus();
  }, [pathname]);

  return (
    <>
      <a className="skip" href="#content">
        {t("app.skipToContent")}
      </a>
      <header className="topbar">
        <div className="in">
          <Link className="brand" to="/">
            {t("app.name")}
          </Link>
          {user || gated ? (
            <nav aria-label={t("nav.main")}>
              <ul className="nav">
                {user ? (
                  <li>
                    <NavLink to="/workspace">{t("nav.profiles")}</NavLink>
                  </li>
                ) : null}
                <li>
                  <NavLink to={ORGANISATION_PATH}>{t("nav.organisation")}</NavLink>
                </li>
                {user?.role === "admin" ? (
                  <li>
                    <NavLink to="/admin">{t("nav.admin")}</NavLink>
                  </li>
                ) : null}
              </ul>
            </nav>
          ) : null}
          <div className="tb-right">
            <LanguageSwitcher />
            {shown ? (
              <>
                <span className="who">{shown.email}</span>
                <Button variant="text" onClick={() => void signOut()}>
                  {t("nav.signOut")}
                </Button>
              </>
            ) : null}
          </div>
        </div>
      </header>
      <main className="wrap" id="content" tabIndex={-1} ref={main}>
        {signOutFailed ? (
          <MessageBanner kind="error">{t("login.unavailable")}</MessageBanner>
        ) : null}
        <Outlet />
      </main>
      <LegalFooter />
    </>
  );
}

/**
 * The footer of every page (#238; mock-up 07-crawler-contact): the privacy notice and the legal
 * notices (published documents, shown in the UI language) and the crawler contact page. Plain links:
 * the footer itself calls no API.
 */
function LegalFooter() {
  const { t } = useTranslation();
  return (
    <footer className="foot">
      <span>{t("app.name")}</span>
      <nav aria-label={t("footer.label")}>
        <ul>
          <li>
            <Link to={LEGAL_DOCUMENT_PATHS.privacy_notice}>{t("footer.privacyNotice")}</Link>
          </li>
          <li>
            <Link to={LEGAL_DOCUMENT_PATHS.legal_notices}>{t("footer.legalNotices")}</Link>
          </li>
          <li>
            <Link to={CRAWLER_CONTACT_PATH}>{t("footer.crawlerContact")}</Link>
          </li>
        </ul>
      </nav>
    </footer>
  );
}
