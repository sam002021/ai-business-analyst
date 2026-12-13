const API = {
  token: localStorage.getItem("aba_token") || "",

  setToken(tok) {
    this.token = tok || "";
    if (tok) localStorage.setItem("aba_token", tok);
    else localStorage.removeItem("aba_token");
  },

  async request(path, options = {}) {
    const headers = options.headers || {};
    if (this.token) headers["Authorization"] = `Bearer ${this.token}`;
    if (!(options.body instanceof FormData) && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const res = await fetch(path, { ...options, headers });
    if (res.status === 401) {
      this.setToken("");
      document.getElementById("auth-overlay").style.display = "flex";
      throw new Error("Session expired. Please sign in.");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || data.error || `Request failed (${res.status})`);
    return data;
  },

  get(path) { return this.request(path); },
  post(path, body) { return this.request(path, { method: "POST", body: JSON.stringify(body) }); },
  patch(path, body) { return this.request(path, { method: "PATCH", body: JSON.stringify(body) }); },
  del(path) { return this.request(path, { method: "DELETE" }); },
  upload(path, formData) { return this.request(path, { method: "POST", body: formData }); },
};
