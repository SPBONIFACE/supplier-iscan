import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Link, NavLink, Outlet, useLocation } from "react-router";
import { useAuth } from "../auth/AuthContext";
import { ORGANISATION_PATH, requiredGate } from "../auth/paths";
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

/** Top bar, skip link, content area and footer shared by every screen (approved layout, mock-ups #4 and #7; legal footer is #47). */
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
  // The administrator area (#48) has its own navigation; only screens that exist are listed.
  const inAdmin = user?.role === "admin" && /^\/admin(\/|$)/.test(pathname);
  const inOrganisations = /^\/admin(\/?$|\/organisations(\/|$))/.test(pathname);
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
            {inAdmin ? <span className="area">{t("nav.admin")}</span> : null}
          </Link>
          {user || gated ? (
            <nav aria-label={t("nav.main")}>
              <ul className="nav">
                {inAdmin ? (
                  <>
                    <li>
                      {/* Current on the organisation pages, not on the other admin screens. */}
                      <Link to="/admin" aria-current={inOrganisations ? "page" : undefined}>
                        {t("nav.organisations")}
                      </Link>
                    </li>
                    <li>
                      <NavLink to="/admin/usage-log">{t("nav.usageLog")}</NavLink>
                    </li>
                    <li>
                      <NavLink to="/admin/errors">{t("nav.errors")}</NavLink>
                    </li>
                    <li>
                      <NavLink to="/admin/provider-settings">{t("nav.providerSettings")}</NavLink>
                    </li>
                  </>
                ) : null}
                {user ? (
                  <li>
                    <NavLink to="/workspace">{t("nav.profiles")}</NavLink>
                  </li>
                ) : null}
                {inAdmin ? null : (
                  <li>
                    <NavLink to={ORGANISATION_PATH}>{t("nav.organisation")}</NavLink>
                  </li>
                )}
                {user?.role === "admin" && !inAdmin ? (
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
    </>
  );
}
