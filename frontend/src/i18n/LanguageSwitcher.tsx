import { Segmented } from "../components/ui";
import { useI18n } from "./index";
import { LANGS, type Lang } from "./messages";

/** KO/EN 즉시 전환. 앱 셸 사이드바 하단(테마 토글 옆)에 두고 localStorage에 저장한다. */
export function LanguageSwitcher() {
  const { lang, setLang, t } = useI18n();
  return (
    <div className="lang-switch">
      <Segmented<Lang>
        label={t("lang.label")}
        value={lang}
        onChange={setLang}
        options={LANGS.map((code) => ({ value: code, label: t(code === "ko" ? "lang.ko" : "lang.en") }))}
      />
    </div>
  );
}
