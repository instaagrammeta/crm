/* Animated Userbot — Mini App SPA (Vue 3 from CDN, no build step). */
(function () {
  const { createApp, reactive, computed, onMounted, ref, watch, h } = Vue;

  // ---- Telegram WebApp setup ----
  const tg = window.Telegram && window.Telegram.WebApp;
  if (tg) { try { tg.expand(); tg.ready(); } catch (_) {} }
  const initData = (tg && tg.initData) || "";

  // Apply theme on <html>: follow Telegram default unless overridden.
  function applyTheme(mode) {
    const cls = document.documentElement.classList;
    cls.remove("theme-light", "theme-dark");
    if (mode === "light") cls.add("theme-light");
    else if (mode === "dark") cls.add("theme-dark");
    else if (tg && tg.colorScheme) cls.add("theme-" + tg.colorScheme);
  }

  // ---- i18n ----
  const I18N = window.__I18N__ || {};
  function makeT(lang) {
    return function t(key, fmt) {
      const bundle = (I18N[lang] && I18N[lang].ui) || (I18N.en && I18N.en.ui) || {};
      let s = bundle[key] || key;
      if (fmt) for (const k in fmt) s = s.replace("{" + k + "}", fmt[k]);
      return s;
    };
  }

  // ---- HTTP helper ----
  async function api(path, body) {
    const res = await fetch("/api/miniapp" + path, {
      method: body ? "POST" : "GET",
      headers: {
        "Content-Type": "application/json",
        Authorization: "tma " + initData,
      },
      body: body ? JSON.stringify(body) : undefined,
    });
    let data = {};
    try { data = await res.json(); } catch (_) {}
    if (!res.ok) {
      const err = new Error(data.error || ("HTTP " + res.status));
      err.code = data.error || ("http_" + res.status);
      err.payload = data;
      throw err;
    }
    return data;
  }

  // ---- App ----
  const App = {
    setup() {
      const state = reactive({
        loading: true,
        toast: "",
        view: "loading",          // "loading" | "phone" | "code" | "password" | "settings"
        lang: "tj",
        themeOverride: null,      // null = follow Telegram, "light", "dark"
        me: null,
        meta: { fonts: [], styles: [], preview: {} },
        // login flow inputs
        phone: "",
        code: "",
        password: "",
        loginErr: "",
        submitting: false,
      });

      const t = computed(() => makeT(state.lang));

      function showToast(msg) {
        state.toast = msg;
        setTimeout(() => (state.toast = ""), 1600);
      }

      // ----- bootstrap -----
      async function load() {
        state.loading = true;
        try {
          const [me, meta] = await Promise.all([api("/me"), api("/meta")]);
          state.me = me;
          state.meta = meta;
          state.lang = me.language || "tj";
          // initial view based on session_status
          chooseView(me.session_status);
        } catch (e) {
          console.error(e);
          showToast("Failed to load");
        } finally {
          state.loading = false;
        }
      }
      function chooseView(status) {
        if (status === "active") state.view = "settings";
        else if (status === "code_sent") state.view = "code";
        else if (status === "password_required") state.view = "password";
        else state.view = "phone";
      }

      // ----- language -----
      async function setLanguage(lang) {
        state.lang = lang;
        try { await api("/language", { language: lang }); } catch (_) {}
      }

      // ----- theme -----
      function setTheme(mode) {
        state.themeOverride = mode;
        applyTheme(mode);
      }

      // ----- login flow -----
      async function startPhone() {
        state.loginErr = "";
        if (!state.phone || state.phone.replace(/\D/g, "").length < 6) {
          state.loginErr = t.value("phone_invalid");
          return;
        }
        state.submitting = true;
        try {
          await api("/login/start", { phone: state.phone.trim() });
          state.view = "code";
        } catch (e) {
          if (e.code === "no_pool") state.loginErr = t.value("no_pool");
          else if (e.code === "phone_invalid") state.loginErr = t.value("phone_invalid");
          else state.loginErr = e.message;
        } finally {
          state.submitting = false;
        }
      }

      async function submitCode() {
        state.loginErr = "";
        const c = state.code.replace(/\D/g, "");
        if (c.length < 4) { state.loginErr = t.value("code_invalid"); return; }
        state.submitting = true;
        try {
          const r = await api("/login/code", { code: c });
          if (r.state === "awaiting_password") state.view = "password";
          else if (r.state === "done") { await load(); showToast(t.value("saved")); }
        } catch (e) {
          state.loginErr = (e.code === "code_invalid") ? t.value("code_invalid") : e.message;
        } finally {
          state.submitting = false;
        }
      }

      async function submitPassword() {
        state.loginErr = "";
        if (!state.password) return;
        state.submitting = true;
        try {
          const r = await api("/login/password", { password: state.password });
          if (r.state === "done") { state.password = ""; await load(); showToast(t.value("saved")); }
        } catch (e) {
          state.loginErr = (e.code === "password_invalid")
            ? t.value("password_invalid") : e.message;
        } finally {
          state.submitting = false;
        }
      }

      function backToPhone() {
        state.code = ""; state.password = ""; state.loginErr = "";
        state.view = "phone";
      }

      // ----- settings -----
      async function patchSettings(patch) {
        const r = await api("/settings", patch);
        state.me.settings = r.settings;
        showToast(t.value("saved"));
      }
      async function togglePause() {
        const newVal = !state.me.paused;
        await api("/pause", { paused: newVal });
        state.me.paused = newVal;
      }
      async function logout() {
        await api("/logout", {});
        await load();
        state.view = "phone";
      }

      onMounted(() => {
        applyTheme(null);
        load();
      });

      // -------- helpers --------
      function setFont(f)  { patchSettings({ font: f }); }
      function setStyle(s) { patchSettings({ style: s }); }
      function setSpeed(v) { patchSettings({ speed: v }); }
      function setCursor(c) {
        if (!c) return;
        patchSettings({ cursor: c.slice(0, 4) });
      }

      return {
        state, t, showToast,
        setLanguage, setTheme,
        startPhone, submitCode, submitPassword, backToPhone,
        setFont, setStyle, setSpeed, setCursor,
        togglePause, logout,
      };
    },

    template: `
      <div class="app">
        <div class="toast" :class="{show: !!state.toast}">{{ state.toast }}</div>

        <!-- TOP BAR -->
        <div class="topbar">
          <h1>{{ t('title') }}</h1>
          <span v-if="state.me && state.me.session_status === 'active'" class="pill ok">● {{ t('status_active') }}</span>
          <span v-else-if="state.me && state.me.session_status === 'logged_out'" class="pill bad">● {{ t('status_logged_out') }}</span>
          <span v-else class="pill">…</span>
        </div>

        <!-- LOADING -->
        <div v-if="state.loading" class="card center"><span class="spinner"></span></div>

        <!-- LOGIN: PHONE -->
        <div v-else-if="state.view === 'phone'">
          <div class="card">
            <h2>{{ t('step_phone_title') }}</h2>
            <p class="hint">{{ t('step_phone_hint') }}</p>
            <div class="field">
              <input type="tel" v-model="state.phone" placeholder="+992 ..." />
              <div v-if="state.loginErr" class="error">{{ state.loginErr }}</div>
            </div>
            <button class="btn full" :disabled="state.submitting" @click="startPhone">
              <span v-if="state.submitting" class="spinner"></span>
              <span v-else>{{ t('next') }}</span>
            </button>
          </div>
          <div class="card">
            <h2>{{ t('language') }}</h2>
            <div class="lang-row">
              <button :class="{active: state.lang==='tj'}" @click="setLanguage('tj')">🇹🇯 Тоҷикӣ</button>
              <button :class="{active: state.lang==='ru'}" @click="setLanguage('ru')">🇷🇺 Русский</button>
              <button :class="{active: state.lang==='en'}" @click="setLanguage('en')">🇬🇧 English</button>
            </div>
            <div class="spacer"></div>
            <h2>{{ t('theme') }}</h2>
            <div class="segmented">
              <button :class="{active: state.themeOverride==='light'}" @click="setTheme('light')">{{ t('theme_light') }}</button>
              <button :class="{active: state.themeOverride==='dark'}"  @click="setTheme('dark')">{{ t('theme_dark') }}</button>
              <button :class="{active: state.themeOverride===null}"    @click="setTheme(null)">Auto</button>
            </div>
          </div>
        </div>

        <!-- LOGIN: CODE -->
        <div v-else-if="state.view === 'code'">
          <div class="card">
            <h2>{{ t('step_code_title') }}</h2>
            <p class="hint">{{ t('step_code_hint') }}</p>
            <div class="field">
              <input type="tel" inputmode="numeric" autocomplete="one-time-code"
                     v-model="state.code" placeholder="12345" maxlength="8" />
              <div v-if="state.loginErr" class="error">{{ state.loginErr }}</div>
            </div>
            <button class="btn full" :disabled="state.submitting" @click="submitCode">
              <span v-if="state.submitting" class="spinner"></span>
              <span v-else>{{ t('next') }}</span>
            </button>
            <div class="spacer"></div>
            <button class="btn ghost full" @click="backToPhone">{{ t('back') }}</button>
          </div>
        </div>

        <!-- LOGIN: PASSWORD -->
        <div v-else-if="state.view === 'password'">
          <div class="card">
            <h2>{{ t('step_password_title') }}</h2>
            <p class="hint">{{ t('step_password_hint') }}</p>
            <div class="field">
              <input type="password" v-model="state.password" />
              <div v-if="state.loginErr" class="error">{{ state.loginErr }}</div>
            </div>
            <button class="btn full" :disabled="state.submitting" @click="submitPassword">
              <span v-if="state.submitting" class="spinner"></span>
              <span v-else>{{ t('next') }}</span>
            </button>
            <div class="spacer"></div>
            <button class="btn ghost full" @click="backToPhone">{{ t('back') }}</button>
          </div>
        </div>

        <!-- SETTINGS -->
        <div v-else-if="state.view === 'settings' && state.me">
          <div class="card">
            <h2>{{ t('settings_title') }}</h2>

            <div class="field">
              <label>{{ t('font') }}</label>
              <select :value="state.me.settings.font" @change="setFont($event.target.value)">
                <option v-for="f in state.meta.fonts" :key="f" :value="f">{{ f }}</option>
              </select>
              <div class="spacer"></div>
              <div class="preview">{{ state.meta.preview[state.me.settings.font] || '—' }}</div>
            </div>

            <div class="field">
              <label>{{ t('style') }}</label>
              <div class="segmented" style="flex-wrap: wrap;">
                <button v-for="s in state.meta.styles" :key="s"
                        :class="{active: state.me.settings.style === s}"
                        @click="setStyle(s)">{{ s }}</button>
              </div>
            </div>

            <div class="field">
              <label>{{ t('speed') }} — {{ state.me.settings.speed }}%</label>
              <input type="range" min="1" max="100" :value="state.me.settings.speed"
                     @change="setSpeed(Number($event.target.value))" />
            </div>

            <div class="field">
              <label>{{ t('cursor') }}</label>
              <input type="text" :value="state.me.settings.cursor"
                     @change="setCursor($event.target.value)" maxlength="4" />
            </div>

            <div class="row" style="justify-content: space-between;">
              <span>{{ t('pause') }}</span>
              <button class="btn" :class="state.me.paused ? 'danger' : 'ghost'" @click="togglePause">
                {{ state.me.paused ? '⏵' : '⏸' }}
              </button>
            </div>
          </div>

          <div class="card">
            <h2>{{ t('stats') }}</h2>
            <div class="stats-grid">
              <div>
                <div class="num">{{ state.me.stats.messages || 0 }}</div>
                <div class="lbl">{{ t('messages') }}</div>
              </div>
              <div>
                <div class="num">{{ state.me.running ? '●' : '○' }}</div>
                <div class="lbl">{{ state.me.running ? t('status_active') : t('status_logged_out') }}</div>
              </div>
            </div>
          </div>

          <div class="card">
            <h2>{{ t('language') }}</h2>
            <div class="lang-row">
              <button :class="{active: state.lang==='tj'}" @click="setLanguage('tj')">🇹🇯 Тоҷикӣ</button>
              <button :class="{active: state.lang==='ru'}" @click="setLanguage('ru')">🇷🇺 Русский</button>
              <button :class="{active: state.lang==='en'}" @click="setLanguage('en')">🇬🇧 English</button>
            </div>
            <div class="spacer"></div>
            <h2>{{ t('theme') }}</h2>
            <div class="segmented">
              <button :class="{active: state.themeOverride==='light'}" @click="setTheme('light')">{{ t('theme_light') }}</button>
              <button :class="{active: state.themeOverride==='dark'}"  @click="setTheme('dark')">{{ t('theme_dark') }}</button>
              <button :class="{active: state.themeOverride===null}"    @click="setTheme(null)">Auto</button>
            </div>
          </div>

          <button class="btn danger full" @click="logout">{{ t('logout') }}</button>
        </div>
      </div>
    `,
  };

  createApp(App).mount("#app");
})();
