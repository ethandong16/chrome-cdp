(() => {
  const visible = (el) => {
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return false;
    const style = getComputedStyle(el);
    return style.visibility !== "hidden" && style.display !== "none" && style.opacity !== "0";
  };
  const passwords = Array.from(
    document.querySelectorAll('input[type="password"]')
  ).filter(visible);
  const otp = Array.from(
    document.querySelectorAll(
      'input[autocomplete="one-time-code"], input[autocomplete="one-time-code webauthn"]'
    )
  ).filter(visible);
  let formInViewport = false;
  if (passwords.length > 0) {
    const form = passwords[0].form || passwords[0].closest("form");
    if (form) {
      const rect = form.getBoundingClientRect();
      formInViewport =
        rect.width > 0 && rect.height > 0 && rect.top < innerHeight && rect.bottom > 0;
    }
  }
  const body = document.body;
  const text = body && body.innerText ? body.innerText : "";
  return {
    password_fields: passwords.length,
    otp_fields: otp.length,
    form_in_viewport: formInViewport,
    text_length: text.trim().length,
  };
})()
