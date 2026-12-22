"use strict";

// Older DingTalk WebViews lack the array method used by Marked and chat recovery.
if (typeof Array.prototype.at !== "function") {
  Object.defineProperty(Array.prototype, "at", {
    configurable: true,
    writable: true,
    value: function at(index) {
      if (this === null || this === undefined) {
        throw new TypeError("Array.prototype.at called on null or undefined");
      }
      const array = Object(this);
      const length = Math.min(
        Math.max(Math.trunc(+array.length) || 0, 0),
        Number.MAX_SAFE_INTEGER,
      );
      const integer = Math.trunc(+index) || 0;
      const position = integer < 0 ? length + integer : integer;
      return position < 0 || position >= length ? undefined : array[position];
    },
  });
}
