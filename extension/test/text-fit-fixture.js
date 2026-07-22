(() => {
  const normalCases = ["wide", "vertical", "title"];
  const allCases = [...normalCases, "long-token"];
  const results = allCases.map((id) => {
    const container = document.getElementById(id);
    const textNode = container.querySelector(".region-text");
    const result = globalThis.PixivAutoTranslateTextFit.fitText(container, textNode);
    return {
      id,
      ...result,
      clientWidth: container.clientWidth,
      clientHeight: container.clientHeight,
      scrollWidth: textNode.scrollWidth,
      scrollHeight: textNode.scrollHeight,
      overflowWrap: getComputedStyle(textNode).overflowWrap,
      wordBreak: getComputedStyle(textNode).wordBreak,
    };
  });

  const failures = [];
  for (const result of results) {
    if (!result.fits) failures.push(`${result.id} still overflows`);
    if (result.fontSize < 8 || result.fontSize > 30) {
      failures.push(`${result.id} used an out-of-range font size`);
    }
    if (result.overflowWrap === "anywhere") {
      failures.push(`${result.id} used overflow-wrap: anywhere`);
    }
    if (result.wordBreak !== "normal") {
      failures.push(`${result.id} changed word-break`);
    }
  }
  for (const id of normalCases) {
    if (results.find((result) => result.id === id).emergencyWrap) {
      failures.push(`${id} broke words instead of fitting whole words`);
    }
  }

  document.body.dataset.testStatus = failures.length ? "failed" : "passed";
  document.getElementById("results").textContent = JSON.stringify(
    { status: document.body.dataset.testStatus, failures, results },
    null,
    2
  );
})();
