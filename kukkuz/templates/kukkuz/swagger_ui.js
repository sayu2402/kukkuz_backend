"use strict";

SwaggerUIBundle({
  url: "{{ schema_url|escapejs }}",
  dom_id: "#swagger-ui",
  presets: [SwaggerUIBundle.presets.apis],
  layout: "BaseLayout",
  ...{{ settings|safe }},
  requestInterceptor(request) {
    // Let the browser send its HttpOnly cookies, and honor the explicit CSRF header.
    const target = new URL(request.url, window.location.href);
    if (target.origin !== window.location.origin) {
      throw new Error("Swagger requests must stay on the documentation origin.");
    }
    request.credentials = "same-origin";
    return request;
  },
});
