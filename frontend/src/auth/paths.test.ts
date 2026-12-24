// The public pages of #238: a 401 there never sends the visitor to sign in (AuthContext), and they
// are not accepted as a return target after sign-in.
import { describe, expect, it } from "vitest";
import { CRAWLER_CONTACT_PATH, isPublicPath, LEGAL_DOCUMENT_PATHS, safeNext } from "./paths";

describe("public pages of the legal footer", () => {
  it("are public, the contact page with or without a trailing slash", () => {
    expect(CRAWLER_CONTACT_PATH).toBe("/crawler");
    for (const path of [
      "/crawler",
      "/crawler/",
      LEGAL_DOCUMENT_PATHS.privacy_notice,
      LEGAL_DOCUMENT_PATHS.legal_notices,
    ]) {
      expect(isPublicPath(path)).toBe(true);
      expect(safeNext(path)).toBeNull();
    }
  });

  it("do not make neighbouring paths public", () => {
    expect(isPublicPath("/crawlers")).toBe(false);
    expect(isPublicPath("/crawler/x")).toBe(false);
    expect(isPublicPath("/legal")).toBe(false);
    expect(isPublicPath("/workspace")).toBe(false);
  });
});
