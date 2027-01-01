/* Toast notification system */

document.addEventListener("DOMContentLoaded", function () {
  var container = document.getElementById("toast-container");
  if (!container) return;

  /* Offline detection toast */
  var offlineToast = document.getElementById("offline-toast");
  if (offlineToast) {
    window.addEventListener("offline", function () {
      offlineToast.classList.remove("toast-hidden");
    });
    window.addEventListener("online", function () {
      offlineToast.classList.add("toast-hidden");
    });
    /* navigator.onLine is not a reliable connectivity signal. An embedded
       browser can report false while the network works perfectly, which
       showed the reader a permanent "you appear to be offline" banner over
       a fully working page. Probe the server before claiming the reader is
       offline, and keep the toast hidden when the probe succeeds. */
    if (navigator.onLine === false) {
      fetch("/health", { method: "HEAD", cache: "no-store" })
        .then(function (response) {
          if (response.ok) offlineToast.classList.add("toast-hidden");
        })
        .catch(function () {
          offlineToast.classList.remove("toast-hidden");
        });
    }
  }

  /* HTMX error handling - show toast with retry on failed requests */
  document.addEventListener("htmx:responseError", function (e) {
    var detail = e.detail;
    var xhr = detail ? detail.xhr : null;
    var requestConfig = detail ? detail.requestConfig : null;
    var status = xhr ? xhr.status : 0;
    var statusText = xhr ? xhr.statusText : "";
    var errorMsg = "Request failed. Please try again.";

    if (xhr && xhr.responseText) {
      try {
        var resp = JSON.parse(xhr.responseText);
        if (resp && resp.error) {
          errorMsg = resp.error;
        }
      } catch (err) {
        if (statusText) errorMsg = statusText;
      }
    }

    var toast = document.createElement("div");
    toast.className = "toast toast-error";

    var msgSpan = document.createElement("span");
    msgSpan.textContent = (status ? "[" + status + "] " : "") + errorMsg;
    toast.appendChild(msgSpan);

    var retryPath = detail && detail.pathInfo ? detail.pathInfo.requestPath : "";
    if (requestConfig && xhr && retryPath) {
      var retryBtn = document.createElement("button");
      retryBtn.className = "toast-retry-btn";
      retryBtn.textContent = "retry";
      retryBtn.addEventListener("click", function () {
        if (typeof htmx !== "undefined" && typeof htmx.ajax === "function") {
          var options = {
            target: detail.target,
            swap: "innerHTML",
          };
          var values = requestConfig.formData || requestConfig.parameters;
          if (values) {
            options.values = values;
          }
          htmx.ajax(requestConfig.verb || "get", retryPath, options);
        }
        clearTimeout(dismissTimer);
        toast.remove();
      });
      toast.appendChild(retryBtn);
    }

    container.appendChild(toast);

    var dismissTimer = setTimeout(function () {
      if (toast.parentNode) toast.remove();
    }, 8000);

    toast._dismissTimer = dismissTimer;

    toast.addEventListener("click", function (e) {
      if (e.target !== retryBtn) {
        clearTimeout(dismissTimer);
        toast.remove();
      }
    });
  });

  /* Generic toast function for programmatic use */
  window.showToast = function (message, type, duration) {
    type = type || "info";
    duration = duration || 4000;

    var toast = document.createElement("div");
    toast.className = "toast toast-" + type;

    var msgSpan = document.createElement("span");
    msgSpan.textContent = message;
    toast.appendChild(msgSpan);

    container.appendChild(toast);

    var dismissTimer = setTimeout(function () {
      if (toast.parentNode) {
        toast.style.opacity = "0";
        setTimeout(function () {
          if (toast.parentNode) toast.remove();
        }, 200);
      }
    }, duration);

    toast.addEventListener("click", function () {
      clearTimeout(dismissTimer);
      toast.style.opacity = "0";
      setTimeout(function () {
        if (toast.parentNode) toast.remove();
      }, 200);
    });
  };
});
