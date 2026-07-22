const assert = require("node:assert/strict");

globalThis.getComputedStyle = (node) => node.computedStyle || node.style;
require("../text-fit.js");

function makeCase({ width, height, padding, text }) {
  const container = {
    clientWidth: width,
    clientHeight: height,
    dataset: {},
    computedStyle: {
      paddingLeft: `${padding}px`,
      paddingRight: `${padding}px`,
      paddingTop: `${padding}px`,
      paddingBottom: `${padding}px`,
    },
  };
  const textNode = {
    textContent: text,
    style: {
      fontSize: "8px",
      lineHeight: "1.2",
      overflowWrap: "normal",
      wordBreak: "normal",
    },
  };
  const availableWidth = width - padding * 2;
  const availableHeight = height - padding * 2;
  const wordWidths = () => {
    const fontSize = Number.parseFloat(textNode.style.fontSize);
    return text.split(/\s+/).map((word) => word.length * fontSize * 0.54);
  };
  Object.defineProperty(textNode, "scrollWidth", {
    get() {
      if (textNode.style.overflowWrap === "break-word") return availableWidth;
      return Math.max(availableWidth, ...wordWidths());
    },
  });
  Object.defineProperty(textNode, "scrollHeight", {
    get() {
      const fontSize = Number.parseFloat(textNode.style.fontSize);
      const widths = wordWidths();
      let lines = 1;
      let current = 0;
      const space = fontSize * 0.54;
      for (const wordWidth of widths) {
        if (
          textNode.style.overflowWrap === "break-word" &&
          wordWidth > availableWidth
        ) {
          if (current > 0) lines += 1;
          lines += Math.ceil(wordWidth / availableWidth) - 1;
          current = wordWidth % availableWidth;
        } else if (current > 0 && current + space + wordWidth > availableWidth) {
          lines += 1;
          current = wordWidth;
        } else {
          current += (current > 0 ? space : 0) + wordWidth;
        }
      }
      return Math.max(fontSize * 1.2, lines * fontSize * 1.2, availableHeight && 0);
    },
  });
  return { container, textNode };
}

const cases = [
  {
    id: "wide",
    width: 360,
    height: 180,
    padding: 10,
    text: "A rare half-elf spirit mage may be able to reach the pinnacle of the kingdom while carrying remarkable magical potential.",
    emergencyWrap: false,
  },
  {
    id: "expanded-vertical",
    width: 220,
    height: 340,
    padding: 10,
    text: "As one of the royal candidates, she possesses extraordinary magical ability and could stand at the summit of the nation.",
    emergencyWrap: false,
  },
  {
    id: "title",
    width: 110,
    height: 90,
    padding: 8,
    text: "Emilia",
    emergencyWrap: false,
  },
  {
    id: "unbreakable-token",
    width: 92,
    height: 120,
    padding: 8,
    text: "Supercalifragilisticexpialidocious",
    emergencyWrap: true,
  },
];

for (const testCase of cases) {
  const { container, textNode } = makeCase(testCase);
  const result = globalThis.PixivAutoTranslateTextFit.fitText(container, textNode);
  assert.equal(result.fits, true, `${testCase.id} should fit`);
  assert.equal(
    result.emergencyWrap,
    testCase.emergencyWrap,
    `${testCase.id} should use the expected word-wrapping mode`
  );
  assert.ok(result.fontSize >= 8 && result.fontSize <= 30);
  assert.notEqual(textNode.style.overflowWrap, "anywhere");
  assert.equal(textNode.style.wordBreak, "normal");
  assert.equal(container.dataset.fitStatus, "fit");
}

console.log(`text-fit: ${cases.length} cases passed`);
