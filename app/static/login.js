const form = document.querySelector("#login-form");
const errorNode = document.querySelector("#login-error");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  errorNode.textContent = "";
  const password = new FormData(form).get("password");
  try {
    const response = await fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
      credentials: "same-origin",
    });
    const result = await response.json();
    if (!response.ok) {
      errorNode.textContent = result.detail || "Не удалось войти.";
      return;
    }
    window.location.assign("/");
  } catch {
    errorNode.textContent = "Не удалось связаться с приложением.";
  }
});

fetch("/api/session", { credentials: "same-origin" })
  .then((response) => response.json())
  .then((session) => {
    if (session.authenticated) window.location.replace("/");
  })
  .catch(() => {});
