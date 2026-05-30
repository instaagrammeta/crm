/* Admin Panel — Vue 3 SPA */
(function () {
  const { createApp, reactive, computed, onMounted } = Vue;

  async function api(path, opts) {
    opts = opts || {};
    const res = await fetch("/api/admin" + path, {
      method: opts.method || (opts.body ? "POST" : "GET"),
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    if (res.status === 401) {
      location.href = "/admin/login";
      return new Promise(() => {});
    }
    let data = {};
    try { data = await res.json(); } catch (_) {}
    if (!res.ok) {
      const err = new Error(data.error || ("HTTP " + res.status));
      err.code = data.error;
      throw err;
    }
    return data;
  }

  function fmtDate(ts) {
    if (!ts) return "—";
    const d = new Date(ts * 1000);
    return d.toISOString().slice(0, 16).replace("T", " ");
  }
  function ago(ts) {
    if (!ts) return "—";
    const s = Math.max(1, Math.floor(Date.now()/1000 - ts));
    if (s < 60)    return s + "s ago";
    if (s < 3600)  return Math.floor(s/60) + "m ago";
    if (s < 86400) return Math.floor(s/3600) + "h ago";
    return Math.floor(s/86400) + "d ago";
  }
  function statusBadge(status, running) {
    if (status === "active" && running) return ['ok', 'Active'];
    if (status === "active" && !running) return ['warn', 'Active (no worker)'];
    if (status === "logged_out") return ['danger', 'Logged out'];
    if (status === "code_sent") return ['warn', 'Code sent'];
    if (status === "password_required") return ['warn', '2FA required'];
    return ['muted', status || '—'];
  }

  const App = {
    setup() {
      const state = reactive({
        page: "dashboard",     // dashboard | users | api_hashes | settings
        loading: true,
        toast: "",
        admin: null,
        stats: null,
        users: [],
        usersTotal: 0,
        apiHashes: [],
        userQuery: "",
        // modals
        addHashOpen: false,
        newHash: { api_id: "", api_hash: "", label: "" },
      });

      function showToast(msg) {
        state.toast = msg;
        setTimeout(() => (state.toast = ""), 1600);
      }

      async function loadDashboard() {
        state.stats = await api("/stats");
      }
      async function loadUsers() {
        const data = await api("/users?limit=200");
        state.users = data.items;
        state.usersTotal = data.total;
      }
      async function loadHashes() {
        const data = await api("/api-hashes");
        state.apiHashes = data.items;
      }

      async function go(page) {
        state.page = page;
        state.loading = true;
        try {
          if (page === "dashboard")   { await Promise.all([loadDashboard(), loadHashes(), loadUsers()]); }
          else if (page === "users")  { await loadUsers(); }
          else if (page === "api_hashes") { await loadHashes(); }
        } finally { state.loading = false; }
      }

      // ---- user actions ----
      async function userAction(uid, action) {
        try {
          await api("/users/" + uid + "/" + action, { method: "POST" });
          await loadUsers();
          showToast("Done");
        } catch (e) { showToast(e.message); }
      }
      async function deleteUser(u) {
        if (!confirm("Permanently delete user " + (u.first_name || u.tg_user_id) + "?")) return;
        try {
          await api("/users/" + u.tg_user_id, { method: "DELETE" });
          await loadUsers();
          showToast("Deleted");
        } catch (e) { showToast(e.message); }
      }

      // ---- api_hash actions ----
      async function addApiHash() {
        try {
          await api("/api-hashes", {
            method: "POST",
            body: {
              api_id: Number(state.newHash.api_id),
              api_hash: state.newHash.api_hash.trim(),
              label: state.newHash.label.trim(),
            },
          });
          state.addHashOpen = false;
          state.newHash = { api_id: "", api_hash: "", label: "" };
          await loadHashes();
          showToast("Added");
        } catch (e) { showToast(e.message); }
      }
      async function toggleHash(h) {
        try {
          await api("/api-hashes/" + h.id + "/toggle", {
            method: "POST",
            body: { enabled: !h.enabled },
          });
          await loadHashes();
        } catch (e) { showToast(e.message); }
      }
      async function deleteHash(h) {
        if (h.used > 0) {
          if (!confirm("This API hash is in use by " + h.used + " users. Delete anyway?")) return;
        } else {
          if (!confirm("Delete this API hash?")) return;
        }
        try {
          await api("/api-hashes/" + h.id, { method: "DELETE" });
          await loadHashes();
          showToast("Deleted");
        } catch (e) { showToast(e.message); }
      }

      async function logout() {
        await api("/logout", { method: "POST" });
        location.href = "/admin/login";
      }

      const filteredUsers = computed(() => {
        const q = state.userQuery.trim().toLowerCase();
        if (!q) return state.users;
        return state.users.filter((u) => {
          return [
            String(u.tg_user_id),
            u.username || "",
            u.first_name || "",
            u.phone || "",
          ].some((v) => v.toLowerCase().includes(q));
        });
      });

      onMounted(async () => {
        try {
          state.admin = await api("/me");
        } catch (e) { return; }
        await go("dashboard");
      });

      return {
        state, fmtDate, ago, statusBadge,
        go, userAction, deleteUser,
        addApiHash, toggleHash, deleteHash,
        logout, filteredUsers,
      };
    },

    template: `
      <div class="layout">
        <aside class="sidebar">
          <div class="brand">
            <div class="logo">⚡</div>
            <div>Userbot Admin</div>
          </div>
          <div class="nav-item" :class="{active: state.page==='dashboard'}"  @click="go('dashboard')">📊 Dashboard</div>
          <div class="nav-item" :class="{active: state.page==='users'}"      @click="go('users')">👥 Users</div>
          <div class="nav-item" :class="{active: state.page==='api_hashes'}" @click="go('api_hashes')">🔑 API Hashes</div>
          <div class="grow"></div>
          <div class="nav-item" @click="logout">🚪 Sign out</div>
          <div class="muted" style="font-size:11px;padding:8px 12px;">{{ state.admin && state.admin.username }}</div>
        </aside>

        <main class="content">

          <!-- DASHBOARD -->
          <section v-if="state.page==='dashboard'">
            <div class="page-head"><h1>Dashboard</h1></div>
            <div v-if="state.stats" class="stats-grid">
              <div class="stat-card"><div class="lbl">Total users</div><div class="num">{{ state.stats.users_total }}</div></div>
              <div class="stat-card"><div class="lbl">Active sessions</div><div class="num">{{ state.stats.users_active }}</div></div>
              <div class="stat-card"><div class="lbl">Messages handled</div><div class="num">{{ state.stats.messages_total }}</div></div>
              <div class="stat-card"><div class="lbl">API hashes online</div><div class="num">{{ state.stats.api_hashes_enabled }}</div></div>
            </div>

            <div class="card">
              <h2>Latest users</h2>
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Telegram</th><th>Phone</th><th>Status</th><th>Messages</th><th>Last seen</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="u in state.users.slice(0, 8)" :key="u.tg_user_id">
                      <td>
                        <div style="font-weight:600">{{ u.first_name || ('id ' + u.tg_user_id) }}</div>
                        <div class="muted" style="font-size:12px">@{{ u.username || '—' }} · <code>{{ u.tg_user_id }}</code></div>
                      </td>
                      <td>{{ u.phone || '—' }}</td>
                      <td>
                        <span class="badge" :class="statusBadge(u.session_status, u.running)[0]">
                          {{ statusBadge(u.session_status, u.running)[1] }}
                        </span>
                      </td>
                      <td>{{ u.messages }}</td>
                      <td class="muted">{{ ago(u.last_seen_at) }}</td>
                    </tr>
                    <tr v-if="!state.users.length">
                      <td colspan="5" class="muted center">No users yet.</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </section>

          <!-- USERS -->
          <section v-else-if="state.page==='users'">
            <div class="page-head">
              <h1>Users <span class="muted" style="font-size:14px;font-weight:400">— {{ state.usersTotal }} total</span></h1>
              <input class="search" placeholder="Search id / username / phone" v-model="state.userQuery" />
            </div>
            <div class="card">
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>User</th><th>Phone</th><th>Status</th><th>Lang</th>
                      <th>Messages</th><th>Last seen</th><th></th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="u in filteredUsers" :key="u.tg_user_id">
                      <td>
                        <div style="font-weight:600">{{ u.first_name || ('id ' + u.tg_user_id) }}</div>
                        <div class="muted" style="font-size:12px">@{{ u.username || '—' }} · <code>{{ u.tg_user_id }}</code></div>
                      </td>
                      <td>{{ u.phone || '—' }}</td>
                      <td>
                        <span class="badge" :class="statusBadge(u.session_status, u.running)[0]">
                          {{ statusBadge(u.session_status, u.running)[1] }}
                        </span>
                        <span v-if="u.paused" class="badge warn" style="margin-left:4px">Paused</span>
                      </td>
                      <td>{{ u.language }}</td>
                      <td>{{ u.messages }}</td>
                      <td class="muted">{{ ago(u.last_seen_at) }}</td>
                      <td>
                        <div class="right">
                          <button v-if="u.running"
                                  class="btn sm warn"
                                  @click="userAction(u.tg_user_id, 'stop')">Stop</button>
                          <button v-else-if="u.session_status === 'active'"
                                  class="btn sm primary"
                                  @click="userAction(u.tg_user_id, 'start')">Start</button>
                          <button class="btn sm" @click="userAction(u.tg_user_id, 'restart')">↻</button>
                          <button class="btn sm danger" @click="deleteUser(u)">✕</button>
                        </div>
                      </td>
                    </tr>
                    <tr v-if="!filteredUsers.length">
                      <td colspan="7" class="muted center">No users match.</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </section>

          <!-- API HASHES -->
          <section v-else-if="state.page==='api_hashes'">
            <div class="page-head">
              <h1>API Hash Pool</h1>
              <button class="btn primary" @click="state.addHashOpen = true">+ Add</button>
            </div>
            <div class="card">
              <p class="muted" style="margin:0 0 16px">
                Each API hash is reused for up to a fixed number of users (set via
                <code>MAX_USERS_PER_API_HASH</code>). When a new user signs in,
                the platform picks the least-loaded enabled hash automatically.
              </p>
              <div class="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Label</th><th>API ID</th><th>API Hash</th>
                      <th>Used</th><th>Status</th><th>Created</th><th></th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="h in state.apiHashes" :key="h.id">
                      <td>{{ h.label || '—' }}</td>
                      <td><code>{{ h.api_id }}</code></td>
                      <td><code style="font-family:ui-monospace,monospace">{{ h.api_hash.slice(0,6) }}…{{ h.api_hash.slice(-4) }}</code></td>
                      <td>{{ h.used }}</td>
                      <td>
                        <span class="badge" :class="h.enabled ? 'ok' : 'muted'">
                          {{ h.enabled ? 'Enabled' : 'Disabled' }}
                        </span>
                      </td>
                      <td class="muted">{{ fmtDate(h.created_at) }}</td>
                      <td>
                        <div class="right">
                          <button class="btn sm" @click="toggleHash(h)">
                            {{ h.enabled ? 'Disable' : 'Enable' }}
                          </button>
                          <button class="btn sm danger" @click="deleteHash(h)">✕</button>
                        </div>
                      </td>
                    </tr>
                    <tr v-if="!state.apiHashes.length">
                      <td colspan="7" class="muted center">No API hashes yet — add one to start onboarding users.</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </section>

        </main>

        <!-- Add API hash modal -->
        <div class="modal-bg" v-if="state.addHashOpen" @click.self="state.addHashOpen = false">
          <div class="modal">
            <h2>Add API hash</h2>
            <div class="field">
              <label>API ID</label>
              <input type="number" v-model="state.newHash.api_id" />
            </div>
            <div class="field">
              <label>API Hash</label>
              <input type="text" v-model="state.newHash.api_hash" />
            </div>
            <div class="field">
              <label>Label (optional)</label>
              <input type="text" v-model="state.newHash.label" />
            </div>
            <div class="row" style="justify-content:flex-end;gap:8px;">
              <button class="btn" @click="state.addHashOpen = false">Cancel</button>
              <button class="btn primary" @click="addApiHash">Save</button>
            </div>
          </div>
        </div>

        <div class="toast" :class="{show: !!state.toast}">{{ state.toast }}</div>
      </div>
    `,
  };

  createApp(App).mount("#app");
})();
