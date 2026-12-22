var Vv = Object.defineProperty;
var Hv = (l, s, d) => s in l ? Vv(l, s, { enumerable: !0, configurable: !0, writable: !0, value: d }) : l[s] = d;
var Ne = (l, s, d) => Hv(l, typeof s != "symbol" ? s + "" : s, d);
var Dm = { exports: {} }, Ga = {}, Nm;
function Kv() {
  if (Nm) return Ga;
  Nm = 1;
  var l = Symbol.for("react.transitional.element"), s = Symbol.for("react.fragment");
  function d(u, f, m) {
    var C = null;
    if (m !== void 0 && (C = "" + m), f.key !== void 0 && (C = "" + f.key), "key" in f) {
      m = {};
      for (var D in f) D !== "key" && (m[D] = f[D]);
    } else m = f;
    return f = m.ref, { $$typeof: l, type: u, key: C, ref: f !== void 0 ? f : null, props: m };
  }
  return Ga.Fragment = s, Ga.jsx = d, Ga.jsxs = d, Ga;
}
var Am;
function Wv() {
  return Am || (Am = 1, Dm.exports = Kv()), Dm.exports;
}
var E = Wv(), ac = { exports: {} }, Qa = {}, Bm = { exports: {} }, Pm = {}, zm;
function Gv() {
  return zm || (zm = 1, (function(l) {
    function s(I, ne) {
      var ee = I.length;
      I.push(ne);
      e: for (; 0 < ee; ) {
        var ze = ee - 1 >>> 1, ce = I[ze];
        if (0 < f(ce, ne)) I[ze] = ne, I[ee] = ce, ee = ze;
        else break e;
      }
    }
    function d(I) {
      return I.length === 0 ? null : I[0];
    }
    function u(I) {
      if (I.length === 0) return null;
      var ne = I[0], ee = I.pop();
      if (ee !== ne) {
        I[0] = ee;
        e: for (var ze = 0, ce = I.length, jn = ce >>> 1; ze < jn; ) {
          var ot = 2 * (ze + 1) - 1, ht = I[ot], g = ot + 1, z = I[g];
          if (0 > f(ht, ee)) g < ce && 0 > f(z, ht) ? (I[ze] = z, I[g] = ee, ze = g) : (I[ze] = ht, I[ot] = ee, ze = ot);
          else if (g < ce && 0 > f(z, ee)) I[ze] = z, I[g] = ee, ze = g;
          else break e;
        }
      }
      return ne;
    }
    function f(I, ne) {
      var ee = I.sortIndex - ne.sortIndex;
      return ee !== 0 ? ee : I.id - ne.id;
    }
    if (l.unstable_now = void 0, typeof performance == "object" && typeof performance.now == "function") {
      var m = performance;
      l.unstable_now = function() {
        return m.now();
      };
    } else {
      var C = Date, D = C.now();
      l.unstable_now = function() {
        return C.now() - D;
      };
    }
    var T = [], P = [], F = 1, y = null, j = 3, H = !1, ae = !1, K = !1, V = !1, fe = typeof setTimeout == "function" ? setTimeout : null, ke = typeof clearTimeout == "function" ? clearTimeout : null, be = typeof setImmediate < "u" ? setImmediate : null;
    function Ue(I) {
      for (var ne = d(P); ne !== null; ) {
        if (ne.callback === null) u(P);
        else if (ne.startTime <= I) u(P), ne.sortIndex = ne.expirationTime, s(T, ne);
        else break;
        ne = d(P);
      }
    }
    function Z(I) {
      if (K = !1, Ue(I), !ae) if (d(T) !== null) ae = !0, le || (le = !0, kn());
      else {
        var ne = d(P);
        ne !== null && Ke(Z, ne.startTime - I);
      }
    }
    var le = !1, M = -1, W = 5, Le = -1;
    function O() {
      return V ? !0 : !(l.unstable_now() - Le < W);
    }
    function en() {
      if (V = !1, le) {
        var I = l.unstable_now();
        Le = I;
        var ne = !0;
        try {
          e: {
            ae = !1, K && (K = !1, ke(M), M = -1), H = !0;
            var ee = j;
            try {
              n: {
                for (Ue(I), y = d(T); y !== null && !(y.expirationTime > I && O()); ) {
                  var ze = y.callback;
                  if (typeof ze == "function") {
                    y.callback = null, j = y.priorityLevel;
                    var ce = ze(y.expirationTime <= I);
                    if (I = l.unstable_now(), typeof ce == "function") {
                      y.callback = ce, Ue(I), ne = !0;
                      break n;
                    }
                    y === d(T) && u(T), Ue(I);
                  } else u(T);
                  y = d(T);
                }
                if (y !== null) ne = !0;
                else {
                  var jn = d(P);
                  jn !== null && Ke(Z, jn.startTime - I), ne = !1;
                }
              }
              break e;
            } finally {
              y = null, j = ee, H = !1;
            }
            ne = void 0;
          }
        } finally {
          ne ? kn() : le = !1;
        }
      }
    }
    var kn;
    if (typeof be == "function") kn = function() {
      be(en);
    };
    else if (typeof MessageChannel < "u") {
      var An = new MessageChannel(), Dt = An.port2;
      An.port1.onmessage = en, kn = function() {
        Dt.postMessage(null);
      };
    } else kn = function() {
      fe(en, 0);
    };
    function Ke(I, ne) {
      M = fe(function() {
        I(l.unstable_now());
      }, ne);
    }
    l.unstable_IdlePriority = 5, l.unstable_ImmediatePriority = 1, l.unstable_LowPriority = 4, l.unstable_NormalPriority = 3, l.unstable_Profiling = null, l.unstable_UserBlockingPriority = 2, l.unstable_cancelCallback = function(I) {
      I.callback = null;
    }, l.unstable_forceFrameRate = function(I) {
      0 > I || 125 < I ? console.error("forceFrameRate takes a positive int between 0 and 125, forcing frame rates higher than 125 fps is not supported") : W = 0 < I ? Math.floor(1e3 / I) : 5;
    }, l.unstable_getCurrentPriorityLevel = function() {
      return j;
    }, l.unstable_next = function(I) {
      switch (j) {
        case 1:
        case 2:
        case 3:
          var ne = 3;
          break;
        default:
          ne = j;
      }
      var ee = j;
      j = ne;
      try {
        return I();
      } finally {
        j = ee;
      }
    }, l.unstable_requestPaint = function() {
      V = !0;
    }, l.unstable_runWithPriority = function(I, ne) {
      switch (I) {
        case 1:
        case 2:
        case 3:
        case 4:
        case 5:
          break;
        default:
          I = 3;
      }
      var ee = j;
      j = I;
      try {
        return ne();
      } finally {
        j = ee;
      }
    }, l.unstable_scheduleCallback = function(I, ne, ee) {
      var ze = l.unstable_now();
      switch (typeof ee == "object" && ee !== null ? (ee = ee.delay, ee = typeof ee == "number" && 0 < ee ? ze + ee : ze) : ee = ze, I) {
        case 1:
          var ce = -1;
          break;
        case 2:
          ce = 250;
          break;
        case 5:
          ce = 1073741823;
          break;
        case 4:
          ce = 1e4;
          break;
        default:
          ce = 5e3;
      }
      return ce = ee + ce, I = { id: F++, callback: ne, priorityLevel: I, startTime: ee, expirationTime: ce, sortIndex: -1 }, ee > ze ? (I.sortIndex = ee, s(P, I), d(T) === null && I === d(P) && (K ? (ke(M), M = -1) : K = !0, Ke(Z, ee - ze))) : (I.sortIndex = ce, s(T, I), ae || H || (ae = !0, le || (le = !0, kn()))), I;
    }, l.unstable_shouldYield = O, l.unstable_wrapCallback = function(I) {
      var ne = j;
      return function() {
        var ee = j;
        j = ne;
        try {
          return I.apply(this, arguments);
        } finally {
          j = ee;
        }
      };
    };
  })(Pm)), Pm;
}
var Mm;
function Qv() {
  return Mm || (Mm = 1, Bm.exports = Gv()), Bm.exports;
}
var Om = { exports: {} }, ue = {}, jm;
function Yv() {
  if (jm) return ue;
  jm = 1;
  var l = Symbol.for("react.transitional.element"), s = Symbol.for("react.portal"), d = Symbol.for("react.fragment"), u = Symbol.for("react.strict_mode"), f = Symbol.for("react.profiler"), m = Symbol.for("react.consumer"), C = Symbol.for("react.context"), D = Symbol.for("react.forward_ref"), T = Symbol.for("react.suspense"), P = Symbol.for("react.memo"), F = Symbol.for("react.lazy"), y = Symbol.for("react.activity"), j = Symbol.for("react.view_transition"), H = Symbol.iterator;
  function ae(g) {
    return g === null || typeof g != "object" ? null : (g = H && g[H] || g["@@iterator"], typeof g == "function" ? g : null);
  }
  var K = { isMounted: function() {
    return !1;
  }, enqueueForceUpdate: function() {
  }, enqueueReplaceState: function() {
  }, enqueueSetState: function() {
  } }, V = Object.assign, fe = {};
  function ke(g, z, Y) {
    this.props = g, this.context = z, this.refs = fe, this.updater = Y || K;
  }
  ke.prototype.isReactComponent = {}, ke.prototype.setState = function(g, z) {
    if (typeof g != "object" && typeof g != "function" && g != null) throw Error("takes an object of state variables to update or a function which returns an object of state variables.");
    this.updater.enqueueSetState(this, g, z, "setState");
  }, ke.prototype.forceUpdate = function(g) {
    this.updater.enqueueForceUpdate(this, g, "forceUpdate");
  };
  function be() {
  }
  be.prototype = ke.prototype;
  function Ue(g, z, Y) {
    this.props = g, this.context = z, this.refs = fe, this.updater = Y || K;
  }
  var Z = Ue.prototype = new be();
  Z.constructor = Ue, V(Z, ke.prototype), Z.isPureReactComponent = !0;
  var le = Array.isArray;
  function M() {
  }
  var W = { H: null, A: null, T: null, S: null }, Le = Object.prototype.hasOwnProperty;
  function O(g, z, Y) {
    var Q = Y.ref;
    return { $$typeof: l, type: g, key: z, ref: Q !== void 0 ? Q : null, props: Y };
  }
  function en(g, z) {
    return O(g.type, z, g.props);
  }
  function kn(g) {
    return typeof g == "object" && g !== null && g.$$typeof === l;
  }
  function An(g) {
    var z = { "=": "=0", ":": "=2" };
    return "$" + g.replace(/[=:]/g, function(Y) {
      return z[Y];
    });
  }
  var Dt = /\/+/g;
  function Ke(g, z) {
    return typeof g == "object" && g !== null && g.key != null ? An("" + g.key) : z.toString(36);
  }
  function I(g) {
    switch (g.status) {
      case "fulfilled":
        return g.value;
      case "rejected":
        throw g.reason;
      default:
        switch (typeof g.status == "string" ? g.then(M, M) : (g.status = "pending", g.then(function(z) {
          g.status === "pending" && (g.status = "fulfilled", g.value = z);
        }, function(z) {
          g.status === "pending" && (g.status = "rejected", g.reason = z);
        })), g.status) {
          case "fulfilled":
            return g.value;
          case "rejected":
            throw g.reason;
        }
    }
    throw g;
  }
  function ne(g, z, Y, Q, Se) {
    var ge = typeof g;
    (ge === "undefined" || ge === "boolean") && (g = null);
    var Fe = !1;
    if (g === null) Fe = !0;
    else switch (ge) {
      case "bigint":
      case "string":
      case "number":
        Fe = !0;
        break;
      case "object":
        switch (g.$$typeof) {
          case l:
          case s:
            Fe = !0;
            break;
          case F:
            return Fe = g._init, ne(Fe(g._payload), z, Y, Q, Se);
        }
    }
    if (Fe) return Se = Se(g), Fe = Q === "" ? "." + Ke(g, 0) : Q, le(Se) ? (Y = "", Fe != null && (Y = Fe.replace(Dt, "$&/") + "/"), ne(Se, z, Y, "", function(Tn) {
      return Tn;
    })) : Se != null && (kn(Se) && (Se = en(Se, Y + (Se.key == null || g && g.key === Se.key ? "" : ("" + Se.key).replace(Dt, "$&/") + "/") + Fe)), z.push(Se)), 1;
    Fe = 0;
    var U = Q === "" ? "." : Q + ":";
    if (le(g)) for (var se = 0; se < g.length; se++) Q = g[se], ge = U + Ke(Q, se), Fe += ne(Q, z, Y, ge, Se);
    else if (se = ae(g), typeof se == "function") for (g = se.call(g), se = 0; !(Q = g.next()).done; ) Q = Q.value, ge = U + Ke(Q, se++), Fe += ne(Q, z, Y, ge, Se);
    else if (ge === "object") {
      if (typeof g.then == "function") return ne(I(g), z, Y, Q, Se);
      throw z = String(g), Error("Objects are not valid as a React child (found: " + (z === "[object Object]" ? "object with keys {" + Object.keys(g).join(", ") + "}" : z) + "). If you meant to render a collection of children, use an array instead.");
    }
    return Fe;
  }
  function ee(g, z, Y) {
    if (g == null) return g;
    var Q = [], Se = 0;
    return ne(g, Q, "", "", function(ge) {
      return z.call(Y, ge, Se++);
    }), Q;
  }
  function ze(g) {
    if (g._status === -1) {
      var z = g._result, Y = z();
      Y.then(function(Q) {
        (g._status === 0 || g._status === -1) && (g._status = 1, g._result = Q, Y.status === void 0 && (Y.status = "fulfilled", Y.value = Q));
      }, function(Q) {
        (g._status === 0 || g._status === -1) && (g._status = 2, g._result = Q, Y.status === void 0 && (Y.status = "rejected", Y.reason = Q));
      }), g._status === -1 && (g._status = 0, g._result = Y);
    }
    if (g._status === 1) return g._result.default;
    throw g._result;
  }
  var ce = typeof reportError == "function" ? reportError : function(g) {
    if (typeof window == "object" && typeof window.ErrorEvent == "function") {
      var z = new window.ErrorEvent("error", { bubbles: !0, cancelable: !0, message: typeof g == "object" && g !== null && typeof g.message == "string" ? String(g.message) : String(g), error: g });
      if (!window.dispatchEvent(z)) return;
    } else if (typeof process == "object" && typeof process.emit == "function") {
      process.emit("uncaughtException", g);
      return;
    }
    console.error(g);
  };
  function jn(g) {
    var z = W.T, Y = {};
    Y.types = z !== null ? z.types : null, W.T = Y;
    try {
      var Q = g(), Se = W.S;
      Se !== null && Se(Y, Q), typeof Q == "object" && Q !== null && typeof Q.then == "function" && Q.then(M, ce);
    } catch (ge) {
      ce(ge);
    } finally {
      z !== null && Y.types !== null && (z.types = Y.types), W.T = z;
    }
  }
  function ot(g) {
    var z = W.T;
    if (z !== null) {
      var Y = z.types;
      Y === null ? z.types = [g] : Y.indexOf(g) === -1 && Y.push(g);
    } else jn(ot.bind(null, g));
  }
  var ht = { map: ee, forEach: function(g, z, Y) {
    ee(g, function() {
      z.apply(this, arguments);
    }, Y);
  }, count: function(g) {
    var z = 0;
    return ee(g, function() {
      z++;
    }), z;
  }, toArray: function(g) {
    return ee(g, function(z) {
      return z;
    }) || [];
  }, only: function(g) {
    if (!kn(g)) throw Error("React.Children.only expected to receive a single React element child.");
    return g;
  } };
  return ue.Activity = y, ue.Children = ht, ue.Component = ke, ue.Fragment = d, ue.Profiler = f, ue.PureComponent = Ue, ue.StrictMode = u, ue.Suspense = T, ue.ViewTransition = j, ue.__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE = W, ue.__COMPILER_RUNTIME = { __proto__: null, c: function(g) {
    return W.H.useMemoCache(g);
  } }, ue.addTransitionType = ot, ue.cache = function(g) {
    return function() {
      return g.apply(null, arguments);
    };
  }, ue.cacheSignal = function() {
    return null;
  }, ue.cloneElement = function(g, z, Y) {
    if (g == null) throw Error("The argument must be a React element, but you passed " + g + ".");
    var Q = V({}, g.props), Se = g.key;
    if (z != null) for (ge in z.key !== void 0 && (Se = "" + z.key), z) !Le.call(z, ge) || ge === "key" || ge === "__self" || ge === "__source" || ge === "ref" && z.ref === void 0 || (Q[ge] = z[ge]);
    var ge = arguments.length - 2;
    if (ge === 1) Q.children = Y;
    else if (1 < ge) {
      for (var Fe = Array(ge), U = 0; U < ge; U++) Fe[U] = arguments[U + 2];
      Q.children = Fe;
    }
    return O(g.type, Se, Q);
  }, ue.createContext = function(g) {
    return g = { $$typeof: C, _currentValue: g, _currentValue2: g, _threadCount: 0, Provider: null, Consumer: null }, g.Provider = g, g.Consumer = { $$typeof: m, _context: g }, g;
  }, ue.createElement = function(g, z, Y) {
    var Q, Se = {}, ge = null;
    if (z != null) for (Q in z.key !== void 0 && (ge = "" + z.key), z) Le.call(z, Q) && Q !== "key" && Q !== "__self" && Q !== "__source" && (Se[Q] = z[Q]);
    var Fe = arguments.length - 2;
    if (Fe === 1) Se.children = Y;
    else if (1 < Fe) {
      for (var U = Array(Fe), se = 0; se < Fe; se++) U[se] = arguments[se + 2];
      Se.children = U;
    }
    if (g && g.defaultProps) for (Q in Fe = g.defaultProps, Fe) Se[Q] === void 0 && (Se[Q] = Fe[Q]);
    return O(g, ge, Se);
  }, ue.createRef = function() {
    return { current: null };
  }, ue.forwardRef = function(g) {
    return { $$typeof: D, render: g };
  }, ue.isValidElement = kn, ue.lazy = function(g) {
    return { $$typeof: F, _payload: { _status: -1, _result: g }, _init: ze };
  }, ue.memo = function(g, z) {
    return { $$typeof: P, type: g, compare: z === void 0 ? null : z };
  }, ue.startTransition = jn, ue.unstable_useCacheRefresh = function() {
    return W.H.useCacheRefresh();
  }, ue.use = function(g) {
    return W.H.use(g);
  }, ue.useActionState = function(g, z, Y) {
    return W.H.useActionState(g, z, Y);
  }, ue.useCallback = function(g, z) {
    return W.H.useCallback(g, z);
  }, ue.useContext = function(g) {
    return W.H.useContext(g);
  }, ue.useDebugValue = function() {
  }, ue.useDeferredValue = function(g, z) {
    return W.H.useDeferredValue(g, z);
  }, ue.useEffect = function(g, z) {
    return W.H.useEffect(g, z);
  }, ue.useEffectEvent = function(g) {
    return W.H.useEffectEvent(g);
  }, ue.useId = function() {
    return W.H.useId();
  }, ue.useImperativeHandle = function(g, z, Y) {
    return W.H.useImperativeHandle(g, z, Y);
  }, ue.useInsertionEffect = function(g, z) {
    return W.H.useInsertionEffect(g, z);
  }, ue.useLayoutEffect = function(g, z) {
    return W.H.useLayoutEffect(g, z);
  }, ue.useMemo = function(g, z) {
    return W.H.useMemo(g, z);
  }, ue.useOptimistic = function(g, z) {
    return W.H.useOptimistic(g, z);
  }, ue.useReducer = function(g, z, Y) {
    return W.H.useReducer(g, z, Y);
  }, ue.useRef = function(g) {
    return W.H.useRef(g);
  }, ue.useState = function(g) {
    return W.H.useState(g);
  }, ue.useSyncExternalStore = function(g, z, Y) {
    return W.H.useSyncExternalStore(g, z, Y);
  }, ue.useTransition = function() {
    return W.H.useTransition();
  }, ue.version = "19.3.1", ue;
}
var Tm;
function hc() {
  return Tm || (Tm = 1, Om.exports = Yv()), Om.exports;
}
var sc = { exports: {} }, bn = {}, Lm;
function Xv() {
  if (Lm) return bn;
  Lm = 1;
  var l = hc();
  function s(F) {
    var y = "https://react.dev/errors/" + F;
    if (1 < arguments.length) {
      y += "?args[]=" + encodeURIComponent(arguments[1]);
      for (var j = 2; j < arguments.length; j++) y += "&args[]=" + encodeURIComponent(arguments[j]);
    }
    return "Minified React error #" + F + "; visit " + y + " for the full message or use the non-minified dev environment for full errors and additional helpful warnings.";
  }
  function d() {
  }
  var u = { d: { f: d, r: function() {
    throw Error(s(522));
  }, D: d, C: d, L: d, m: d, X: d, S: d, M: d }, p: 0, findDOMNode: null }, f = Symbol.for("react.portal"), m = Symbol.for("react.recoverable"), C = Symbol.for("react.optimistic_key");
  function D(F, y, j) {
    var H = 3 < arguments.length && arguments[3] !== void 0 ? arguments[3] : null;
    return { $$typeof: f, key: H == null ? null : H === C ? C : "" + H, children: F, containerInfo: y, implementation: j };
  }
  var T = l.__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE;
  function P(F, y) {
    if (F === "font") return "";
    if (typeof y == "string") return y === "use-credentials" ? y : "";
  }
  return bn.__DOM_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE = u, bn.browser = function(F) {
    return { $$typeof: m, _reason: F };
  }, bn.createPortal = function(F, y) {
    var j = 2 < arguments.length && arguments[2] !== void 0 ? arguments[2] : null;
    if (!y || y.nodeType !== 1 && y.nodeType !== 9 && y.nodeType !== 11) throw Error(s(299));
    return D(F, y, null, j);
  }, bn.flushSync = function(F) {
    var y = T.T, j = u.p;
    try {
      if (T.T = null, u.p = 2, F) return F();
    } finally {
      T.T = y, u.p = j, u.d.f();
    }
  }, bn.preconnect = function(F, y) {
    typeof F == "string" && (y ? (y = y.crossOrigin, y = typeof y == "string" ? y === "use-credentials" ? y : "" : void 0) : y = null, u.d.C(F, y));
  }, bn.prefetchDNS = function(F) {
    typeof F == "string" && u.d.D(F);
  }, bn.preinit = function(F, y) {
    if (typeof F == "string" && y && typeof y.as == "string") {
      var j = y.as, H = P(j, y.crossOrigin), ae = typeof y.integrity == "string" ? y.integrity : void 0, K = typeof y.fetchPriority == "string" ? y.fetchPriority : void 0;
      j === "style" ? u.d.S(F, typeof y.precedence == "string" ? y.precedence : void 0, { crossOrigin: H, integrity: ae, fetchPriority: K }) : j === "script" && u.d.X(F, { crossOrigin: H, integrity: ae, fetchPriority: K, nonce: typeof y.nonce == "string" ? y.nonce : void 0 });
    }
  }, bn.preinitModule = function(F, y) {
    if (typeof F == "string") if (typeof y == "object" && y !== null) {
      if (y.as == null || y.as === "script") {
        var j = P(y.as, y.crossOrigin);
        u.d.M(F, { crossOrigin: j, integrity: typeof y.integrity == "string" ? y.integrity : void 0, nonce: typeof y.nonce == "string" ? y.nonce : void 0, fetchPriority: typeof y.fetchPriority == "string" ? y.fetchPriority : void 0 });
      }
    } else y == null && u.d.M(F);
  }, bn.preload = function(F, y) {
    if (typeof F == "string" && typeof y == "object" && y !== null && typeof y.as == "string") {
      var j = y.as, H = P(j, y.crossOrigin);
      u.d.L(F, j, { crossOrigin: H, integrity: typeof y.integrity == "string" ? y.integrity : void 0, nonce: typeof y.nonce == "string" ? y.nonce : void 0, type: typeof y.type == "string" ? y.type : void 0, fetchPriority: typeof y.fetchPriority == "string" ? y.fetchPriority : void 0, referrerPolicy: typeof y.referrerPolicy == "string" ? y.referrerPolicy : void 0, imageSrcSet: typeof y.imageSrcSet == "string" ? y.imageSrcSet : void 0, imageSizes: typeof y.imageSizes == "string" ? y.imageSizes : void 0, media: typeof y.media == "string" ? y.media : void 0 });
    }
  }, bn.preloadModule = function(F, y) {
    if (typeof F == "string") if (y) {
      var j = P(y.as, y.crossOrigin);
      u.d.m(F, { as: typeof y.as == "string" && y.as !== "script" ? y.as : void 0, crossOrigin: j, integrity: typeof y.integrity == "string" ? y.integrity : void 0, nonce: typeof y.nonce == "string" ? y.nonce : void 0, fetchPriority: typeof y.fetchPriority == "string" ? y.fetchPriority : void 0 });
    } else u.d.m(F);
  }, bn.requestFormReset = function(F) {
    u.d.r(F);
  }, bn.unstable_batchedUpdates = function(F, y) {
    return F(y);
  }, bn.useFormState = function(F, y, j) {
    return T.H.useFormState(F, y, j);
  }, bn.useFormStatus = function() {
    return T.H.useHostTransitionStatus();
  }, bn.version = "19.3.1", bn;
}
var Im;
function Jv() {
  if (Im) return sc.exports;
  Im = 1;
  function l() {
    if (!(typeof __REACT_DEVTOOLS_GLOBAL_HOOK__ > "u" || typeof __REACT_DEVTOOLS_GLOBAL_HOOK__.checkDCE != "function")) try {
      __REACT_DEVTOOLS_GLOBAL_HOOK__.checkDCE(l);
    } catch (s) {
      console.error(s);
    }
  }
  return l(), sc.exports = Xv(), sc.exports;
}
var Rm;
function Zv() {
  if (Rm) return Qa;
  Rm = 1;
  var l = Qv(), s = hc(), d = Jv();
  function u(e) {
    var n = "https://react.dev/errors/" + e;
    if (1 < arguments.length) {
      n += "?args[]=" + encodeURIComponent(arguments[1]);
      for (var t = 2; t < arguments.length; t++) n += "&args[]=" + encodeURIComponent(arguments[t]);
    }
    return "Minified React error #" + e + "; visit " + n + " for the full message or use the non-minified dev environment for full errors and additional helpful warnings.";
  }
  function f(e) {
    return !(!e || e.nodeType !== 1 && e.nodeType !== 9 && e.nodeType !== 11);
  }
  function m(e) {
    for (var n = e, t = n; t && !t.alternate; ) n = t, (n.flags & 4098) !== 0 && (e = n.return), t = n.return;
    for (; n.return; ) n = n.return;
    return n.tag === 3 ? e : null;
  }
  function C(e) {
    if (e.tag === 13) {
      var n = e.memoizedState;
      if (n === null && (e = e.alternate, e !== null && (n = e.memoizedState)), n !== null) return n.dehydrated;
    }
    return null;
  }
  function D(e) {
    if (e.tag === 31) {
      var n = e.memoizedState;
      if (n === null && (e = e.alternate, e !== null && (n = e.memoizedState)), n !== null) return n.dehydrated;
    }
    return null;
  }
  function T(e) {
    if (m(e) !== e) throw Error(u(188));
  }
  function P(e) {
    var n = e.alternate;
    if (!n) {
      if (n = m(e), n === null) throw Error(u(188));
      return n !== e ? null : e;
    }
    for (var t = e, r = n; ; ) {
      var o = t.return;
      if (o === null) break;
      var a = o.alternate;
      if (a === null) {
        if (r = o.return, r !== null) {
          t = r;
          continue;
        }
        break;
      }
      if (o.child === a.child) {
        for (a = o.child; a; ) {
          if (a === t) return T(o), e;
          if (a === r) return T(o), n;
          a = a.sibling;
        }
        throw Error(u(188));
      }
      if (t.return !== r.return) t = o, r = a;
      else {
        for (var i = !1, c = o.child; c; ) {
          if (c === t) {
            i = !0, t = o, r = a;
            break;
          }
          if (c === r) {
            i = !0, r = o, t = a;
            break;
          }
          c = c.sibling;
        }
        if (!i) {
          for (c = a.child; c; ) {
            if (c === t) {
              i = !0, t = a, r = o;
              break;
            }
            if (c === r) {
              i = !0, r = a, t = o;
              break;
            }
            c = c.sibling;
          }
          if (!i) throw Error(u(189));
        }
      }
      if (t.alternate !== r) throw Error(u(190));
    }
    if (t.tag !== 3) throw Error(u(188));
    return t.stateNode.current === t ? e : n;
  }
  function F(e) {
    var n = e.tag;
    if (n === 5 || n === 26 || n === 27 || n === 6) return e;
    for (e = e.child; e !== null; ) {
      if (n = F(e), n !== null) return n;
      e = e.sibling;
    }
    return null;
  }
  function y(e, n, t, r, o, a) {
    for (; e !== null; ) {
      if ((e.tag === 5 || e.tag === 27 || e.tag === 6) && t(e, r, o, a) || (e.tag !== 22 || e.memoizedState === null) && (n || e.tag !== 5 && e.tag !== 27) && y(e.child, n, t, r, o, a)) return !0;
      e = e.sibling;
    }
    return !1;
  }
  function j(e) {
    for (e = e.return; e !== null; ) {
      if (e.tag === 3 || e.tag === 5 || e.tag === 27) return e;
      e = e.return;
    }
    return null;
  }
  function H(e) {
    var n = !1;
    for (e = e.return; e !== null && (e.tag === 4 && (n = !0), !(e.tag === 3 || e.tag === 5 || e.tag === 27)); ) e = e.return;
    return n;
  }
  function ae(e) {
    var n = [null, null], t = j(e);
    return t === null || K(n, e, t.child, { foundSelf: !1 }), n;
  }
  function K(e, n, t, r) {
    for (; t !== null; ) {
      if (t === n) r.foundSelf = !0;
      else if (t.tag === 5 || t.tag === 27 || t.tag === 6) {
        if (r.foundSelf) return e[1] = t, !0;
        e[0] = t;
      } else if ((t.tag !== 22 || t.memoizedState === null) && K(e, n, t.child, r)) return !0;
      t = t.sibling;
    }
    return !1;
  }
  function V(e) {
    switch (e.tag) {
      case 5:
      case 27:
      case 6:
        return e.stateNode;
      case 3:
        return e.stateNode.containerInfo;
      default:
        throw Error(u(559));
    }
  }
  var fe = null, ke = null;
  function be(e, n, t) {
    return e === t ? !0 : e === n ? (fe = e, !0) : !1;
  }
  function Ue(e, n, t) {
    return e === t ? (ke = e, !1) : e === n ? (ke !== null && (fe = e), !0) : !1;
  }
  function Z(e) {
    if (e === null) return null;
    do
      e = e === null ? null : e.return;
    while (e && e.tag !== 5 && e.tag !== 27 && e.tag !== 3);
    return e || null;
  }
  function le(e, n, t) {
    for (var r = 0, o = e; o; o = t(o)) r++;
    o = 0;
    for (var a = n; a; a = t(a)) o++;
    for (; 0 < r - o; ) e = t(e), r--;
    for (; 0 < o - r; ) n = t(n), o--;
    for (; r--; ) {
      if (e === n || n !== null && e === n.alternate) return e;
      e = t(e), n = t(n);
    }
    return null;
  }
  var M = Object.assign, W = Symbol.for("react.element"), Le = Symbol.for("react.transitional.element"), O = Symbol.for("react.portal"), en = Symbol.for("react.fragment"), kn = Symbol.for("react.strict_mode"), An = Symbol.for("react.profiler"), Dt = Symbol.for("react.consumer"), Ke = Symbol.for("react.context"), I = Symbol.for("react.forward_ref"), ne = Symbol.for("react.suspense"), ee = Symbol.for("react.suspense_list"), ze = Symbol.for("react.memo"), ce = Symbol.for("react.lazy"), jn = Symbol.for("react.activity"), ot = Symbol.for("react.legacy_hidden"), ht = Symbol.for("react.memo_cache_sentinel"), g = Symbol.for("react.view_transition"), z = Symbol.for("react.recoverable"), Y = Symbol.iterator;
  function Q(e) {
    return e === null || typeof e != "object" ? null : (e = Y && e[Y] || e["@@iterator"], typeof e == "function" ? e : null);
  }
  var Se = Symbol.for("react.client.reference");
  function ge(e) {
    if (e == null) return null;
    if (typeof e == "function") return e.$$typeof === Se ? null : e.displayName || e.name || null;
    if (typeof e == "string") return e;
    switch (e) {
      case en:
        return "Fragment";
      case An:
        return "Profiler";
      case kn:
        return "StrictMode";
      case ne:
        return "Suspense";
      case ee:
        return "SuspenseList";
      case jn:
        return "Activity";
      case g:
        return "ViewTransition";
    }
    if (typeof e == "object") switch (e.$$typeof) {
      case O:
        return "Portal";
      case Ke:
        return e.displayName || "Context";
      case Dt:
        return (e._context.displayName || "Context") + ".Consumer";
      case I:
        var n = e.render;
        return e = e.displayName, e || (e = n.displayName || n.name || "", e = e !== "" ? "ForwardRef(" + e + ")" : "ForwardRef"), e;
      case ze:
        return n = e.displayName || null, n !== null ? n : ge(e.type) || "Memo";
      case ce:
        n = e._payload, e = e._init;
        try {
          return ge(e(n));
        } catch {
        }
    }
    return null;
  }
  var Fe = Array.isArray, U = s.__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE, se = d.__DOM_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE, Tn = { pending: !1, data: null, method: null, action: null }, to = [], Me = -1;
  function Kn(e) {
    return { current: e };
  }
  function Ye(e) {
    0 > Me || (e.current = to[Me], to[Me] = null, Me--);
  }
  function Ie(e, n) {
    Me++, to[Me] = e.current, e.current = n;
  }
  var En = Kn(null), Kt = Kn(null), at = Kn(null), ro = Kn(null);
  function Wt(e, n) {
    switch (Ie(at, n), Ie(Kt, e), Ie(En, null), n.nodeType) {
      case 9:
      case 11:
        e = (e = n.documentElement) && (e = e.namespaceURI) ? Tp(e) : 0;
        break;
      default:
        if (e = n.tagName, n = n.namespaceURI) n = Tp(n), e = Lp(n, e);
        else switch (e) {
          case "svg":
            e = 1;
            break;
          case "math":
            e = 2;
            break;
          default:
            e = 0;
        }
    }
    Ye(En), Ie(En, e);
  }
  function Gt() {
    Ye(En), Ye(Kt), Ye(at);
  }
  function xr(e) {
    var n = e.memoizedState;
    n !== null && (Zo._currentValue = n.memoizedState, Ie(ro, e)), n = En.current;
    var t = Lp(n, e.type);
    n !== t && (Ie(Kt, e), Ie(En, t));
  }
  function oo(e) {
    Kt.current === e && (Ye(En), Ye(Kt)), ro.current === e && (Ye(ro), Zo._currentValue = Tn);
  }
  var Fr, Ya;
  function Wn(e) {
    if (Fr === void 0) try {
      throw Error();
    } catch (t) {
      var n = t.stack.trim().match(/\n( *(at )?)/);
      Fr = n && n[1] || "", Ya = -1 < t.stack.indexOf(`
    at`) ? " (<anonymous>)" : -1 < t.stack.indexOf("@") ? "@unknown:0:0" : "";
    }
    return `
` + Fr + e + Ya;
  }
  var ve = !1;
  function sn(e, n) {
    if (!e || ve) return "";
    ve = !0;
    var t = Error.prepareStackTrace;
    Error.prepareStackTrace = void 0;
    try {
      var r = { DetermineComponentFrameRoot: function() {
        try {
          if (n) {
            var A = function() {
              throw Error();
            };
            if (Object.defineProperty(A.prototype, "props", { set: function() {
              throw Error();
            } }), typeof Reflect == "object" && Reflect.construct) {
              try {
                Reflect.construct(A, []);
              } catch (L) {
                var v = L;
              }
              Reflect.construct(e, [], A);
            } else {
              try {
                A.call();
              } catch (L) {
                v = L;
              }
              A = !1;
              try {
                var S = Object.getOwnPropertyDescriptor(e.prototype, "props");
                Object.defineProperty(e.prototype, "props", { configurable: !0, set: function() {
                  throw Error();
                } }), A = !0, new e();
              } finally {
                A && (S !== void 0 ? Object.defineProperty(e.prototype, "props", S) : delete e.prototype.props);
              }
            }
          } else {
            try {
              throw Error();
            } catch (L) {
              v = L;
            }
            (A = e()) && typeof A.catch == "function" && A.catch(function() {
            });
          }
        } catch (L) {
          if (L && v && typeof L.stack == "string") return [L.stack, v.stack];
        }
        return [null, null];
      } };
      r.DetermineComponentFrameRoot.displayName = "DetermineComponentFrameRoot";
      var o = Object.getOwnPropertyDescriptor(r.DetermineComponentFrameRoot, "name");
      o && o.configurable && Object.defineProperty(r.DetermineComponentFrameRoot, "name", { value: "DetermineComponentFrameRoot" });
      var a = r.DetermineComponentFrameRoot(), i = a[0], c = a[1];
      if (i && c) {
        var p = i.split(`
`), k = c.split(`
`);
        for (o = r = 0; r < p.length && !p[r].includes("DetermineComponentFrameRoot"); ) r++;
        for (; o < k.length && !k[o].includes("DetermineComponentFrameRoot"); ) o++;
        if (r === p.length || o === k.length) for (r = p.length - 1, o = k.length - 1; 1 <= r && 0 <= o && p[r] !== k[o]; ) o--;
        for (; 1 <= r && 0 <= o; r--, o--) if (p[r] !== k[o]) {
          if (r !== 1 || o !== 1) do
            if (r--, o--, 0 > o || p[r] !== k[o]) {
              var x = `
` + p[r].replace(" at new ", " at ");
              return e.displayName && x.includes("<anonymous>") && (x = x.replace("<anonymous>", e.displayName)), x;
            }
          while (1 <= r && 0 <= o);
          break;
        }
      }
    } finally {
      ve = !1, Error.prepareStackTrace = t;
    }
    return (t = e ? e.displayName || e.name : "") ? Wn(t) : "";
  }
  function ao(e, n) {
    switch (e.tag) {
      case 26:
      case 27:
      case 5:
        return Wn(e.type);
      case 16:
        return Wn("Lazy");
      case 13:
        return e.child !== n && n !== null ? Wn("Suspense Fallback") : Wn("Suspense");
      case 19:
        return Wn("SuspenseList");
      case 0:
      case 15:
        return sn(e.type, !1);
      case 11:
        return sn(e.type.render, !1);
      case 1:
        return sn(e.type, !0);
      case 31:
        return Wn("Activity");
      case 30:
        return Wn("ViewTransition");
      default:
        return "";
    }
  }
  function Qt(e) {
    try {
      var n = "", t = null;
      do
        n += ao(e, t), t = e, e = e.return;
      while (e);
      return n;
    } catch (r) {
      return `
Error generating stack: ` + r.message + `
` + r.stack;
    }
  }
  var Nt = Object.prototype.hasOwnProperty, Yt = l.unstable_scheduleCallback, Xt = l.unstable_cancelCallback, ta = l.unstable_shouldYield, so = l.unstable_requestPaint, wn = l.unstable_now, Fi = l.unstable_getCurrentPriorityLevel, Xa = l.unstable_ImmediatePriority, Dr = l.unstable_UserBlockingPriority, io = l.unstable_NormalPriority, Di = l.unstable_LowPriority, Gn = l.unstable_IdlePriority, st = l.log, Ni = l.unstable_setDisableYieldValue, Nr = null, _n = null;
  function gt(e) {
    if (typeof st == "function" && Ni(e), _n && typeof _n.setStrictMode == "function") try {
      _n.setStrictMode(Nr, e);
    } catch {
    }
  }
  var Sn = Math.clz32 ? Math.clz32 : Pi, Ai = Math.log, Bi = Math.LN2;
  function Pi(e) {
    return e >>>= 0, e === 0 ? 32 : 31 - (Ai(e) / Bi | 0) | 0;
  }
  var uo = 256, lo = 262144, co = 4194304;
  function At(e) {
    var n = e & 42;
    if (n !== 0) return n;
    switch (e & -e) {
      case 1:
        return 1;
      case 2:
        return 2;
      case 4:
        return 4;
      case 8:
        return 8;
      case 16:
        return 16;
      case 32:
        return 32;
      case 64:
        return 64;
      case 128:
        return 128;
      case 256:
      case 512:
      case 1024:
      case 2048:
      case 4096:
      case 8192:
      case 16384:
      case 32768:
      case 65536:
      case 131072:
        return e & -e;
      case 262144:
      case 524288:
      case 1048576:
      case 2097152:
        return e & 3932160;
      case 4194304:
      case 8388608:
      case 16777216:
      case 33554432:
        return e & 62914560;
      case 67108864:
        return 67108864;
      case 134217728:
        return 134217728;
      case 268435456:
        return 268435456;
      case 536870912:
        return 536870912;
      case 1073741824:
        return 0;
      default:
        return e;
    }
  }
  function fo(e, n, t) {
    var r = e.pendingLanes;
    if (r === 0) return 0;
    var o = 0, a = e.suspendedLanes, i = e.pingedLanes;
    e = e.warmLanes;
    var c = r & 134217727;
    return c !== 0 ? (r = c & ~a, r !== 0 ? o = At(r) : (i &= c, i !== 0 ? o = At(i) : t || (t = c & ~e, t !== 0 && (o = At(t))))) : (c = r & ~a, c !== 0 ? o = At(c) : i !== 0 ? o = At(i) : t || (t = r & ~e, t !== 0 && (o = At(t)))), o === 0 ? 0 : n !== 0 && n !== o && (n & a) === 0 && (a = o & -o, t = n & -n, a >= t || a === 32 && (t & 4194048) !== 0) ? n : o;
  }
  function Ar(e, n) {
    return (e.pendingLanes & ~(e.suspendedLanes & ~e.pingedLanes) & n) === 0;
  }
  function Ja(e, n) {
    (n & 8) !== 0 && (n |= n & 32);
    var t = e.entangledLanes;
    if (t !== 0) for (e = e.entanglements, t &= n; 0 < t; ) {
      var r = 31 - Sn(t), o = 1 << r;
      n |= e[r], t &= ~o;
    }
    return n;
  }
  function ra(e, n) {
    switch (e) {
      case 1:
      case 2:
      case 4:
      case 8:
      case 64:
        return n + 250;
      case 16:
      case 32:
      case 128:
      case 256:
      case 512:
      case 1024:
      case 2048:
      case 4096:
      case 8192:
      case 16384:
      case 32768:
      case 65536:
      case 131072:
      case 262144:
      case 524288:
      case 1048576:
      case 2097152:
        return n + 5e3;
      case 4194304:
      case 8388608:
      case 16777216:
      case 33554432:
        return -1;
      case 67108864:
      case 134217728:
      case 268435456:
      case 536870912:
      case 1073741824:
        return -1;
      default:
        return -1;
    }
  }
  function po() {
    var e = co;
    return co <<= 1, (co & 62914560) === 0 && (co = 4194304), e;
  }
  function Jt(e) {
    for (var n = [], t = 0; 31 > t; t++) n.push(e);
    return n;
  }
  function Br(e, n) {
    e.pendingLanes |= n, n !== 268435456 && (e.suspendedLanes = 0, e.pingedLanes = 0, e.warmLanes = 0);
  }
  function zi(e, n, t, r, o, a) {
    var i = e.pendingLanes;
    e.pendingLanes = t, e.suspendedLanes = 0, e.pingedLanes = 0, e.warmLanes = 0, e.expiredLanes &= t, e.entangledLanes &= t, e.errorRecoveryDisabledLanes &= t, e.shellSuspendCounter = 0;
    var c = e.entanglements, p = e.expirationTimes, k = e.hiddenUpdates;
    for (t = i & ~t; 0 < t; ) {
      var x = 31 - Sn(t), A = 1 << x;
      c[x] = 0, p[x] = -1;
      var v = k[x];
      if (v !== null) for (k[x] = null, x = 0; x < v.length; x++) {
        var S = v[x];
        S !== null && (S.lane &= -536870913);
      }
      t &= ~A;
    }
    r !== 0 && Za(e, r, 0), a !== 0 && o === 0 && e.tag !== 0 && (e.suspendedLanes |= a & ~(i & ~n));
  }
  function Za(e, n, t) {
    e.pendingLanes |= n, e.suspendedLanes &= ~n;
    var r = 31 - Sn(n);
    e.entangledLanes |= n, e.entanglements[r] = e.entanglements[r] | 1073741824 | t & 261930;
  }
  function es(e, n) {
    var t = e.entangledLanes |= n;
    for (e = e.entanglements; t; ) {
      var r = 31 - Sn(t), o = 1 << r;
      o & n | e[r] & n && (e[r] |= n), t &= ~o;
    }
  }
  function ns(e, n) {
    var t = n & -n;
    return t = (t & 42) !== 0 ? 1 : mo(t), (t & (e.suspendedLanes | n)) !== 0 ? 0 : t;
  }
  function mo(e) {
    switch (e) {
      case 2:
        e = 1;
        break;
      case 8:
        e = 4;
        break;
      case 32:
        e = 16;
        break;
      case 256:
      case 512:
      case 1024:
      case 2048:
      case 4096:
      case 8192:
      case 16384:
      case 32768:
      case 65536:
      case 131072:
      case 262144:
      case 524288:
      case 1048576:
      case 2097152:
      case 4194304:
      case 8388608:
      case 16777216:
      case 33554432:
        e = 128;
        break;
      case 268435456:
        e = 134217728;
        break;
      default:
        e = 0;
    }
    return e;
  }
  function ho(e) {
    return e &= -e, 2 < e ? 8 < e ? (e & 134217727) !== 0 ? 32 : 268435456 : 8 : 2;
  }
  function oa() {
    var e = se.p;
    return e !== 0 ? e : (e = window.event, e === void 0 ? 32 : wm(e.type));
  }
  function aa(e, n) {
    var t = se.p;
    try {
      return se.p = e, n();
    } finally {
      se.p = t;
    }
  }
  var Qn = Math.random().toString(36).slice(2), nn = "__reactFiber$" + Qn, pn = "__reactProps$" + Qn, Bt = "__reactContainer$" + Qn, w = "__reactEvents$" + Qn, B = "__reactListeners$" + Qn, $ = "__reactHandles$" + Qn, J = "__reactResources$" + Qn, te = "__reactMarker$" + Qn, he = "__reactLoad$" + Qn;
  function He(e) {
    delete e[nn], delete e[pn], delete e[B], delete e[$];
  }
  function de(e) {
    var n;
    if (n = e[nn]) return n;
    for (var t = e.parentNode; t; ) {
      if (n = t[Bt] || t[nn]) {
        if (t = n.alternate, n.child !== null || t !== null && t.child !== null) for (e = nm(e); e !== null; ) {
          if (t = e[nn]) return t;
          e = nm(e);
        }
        return n;
      }
      e = t, t = e.parentNode;
    }
    return null;
  }
  function Ge(e) {
    if (e = e[nn] || e[Bt]) {
      var n = e.tag;
      if (n === 5 || n === 6 || n === 13 || n === 31 || n === 26 || n === 27 || n === 3) return e;
    }
    return null;
  }
  function Pr(e) {
    var n = e.tag;
    if (n === 5 || n === 26 || n === 27 || n === 6) return e.stateNode;
    throw Error(u(33));
  }
  function Zt(e) {
    var n = e[J];
    return n || (n = e[J] = { hoistableStyles: /* @__PURE__ */ new Map(), hoistableScripts: /* @__PURE__ */ new Map() }), n;
  }
  function ln(e) {
    e[te] = !0;
  }
  function vc(e) {
    e[he] = void 0;
  }
  var yc = /* @__PURE__ */ new Set(), bc = {};
  function zr(e, n) {
    go(e, n), go(e + "Capture", n);
  }
  function go(e, n) {
    for (bc[e] = n, e = 0; e < n.length; e++) yc.add(n[e]);
  }
  var uh = RegExp("^[:A-Z_a-z\\u00C0-\\u00D6\\u00D8-\\u00F6\\u00F8-\\u02FF\\u0370-\\u037D\\u037F-\\u1FFF\\u200C-\\u200D\\u2070-\\u218F\\u2C00-\\u2FEF\\u3001-\\uD7FF\\uF900-\\uFDCF\\uFDF0-\\uFFFD][:A-Z_a-z\\u00C0-\\u00D6\\u00D8-\\u00F6\\u00F8-\\u02FF\\u0370-\\u037D\\u037F-\\u1FFF\\u200C-\\u200D\\u2070-\\u218F\\u2C00-\\u2FEF\\u3001-\\uD7FF\\uF900-\\uFDCF\\uFDF0-\\uFFFD\\-.0-9\\u00B7\\u0300-\\u036F\\u203F-\\u2040]*$"), kc = {}, wc = {};
  function lh(e) {
    return Nt.call(wc, e) ? !0 : Nt.call(kc, e) ? !1 : uh.test(e) ? wc[e] = !0 : (kc[e] = !0, !1);
  }
  var Ae = !1;
  function Ec() {
    var e = Ae;
    return Ae = !1, e;
  }
  function ts(e, n, t) {
    if (lh(n)) if (t === null) e.removeAttribute(n);
    else {
      switch (typeof t) {
        case "undefined":
        case "function":
        case "symbol":
          e.removeAttribute(n);
          return;
        case "boolean":
          var r = n.toLowerCase().slice(0, 5);
          if (r !== "data-" && r !== "aria-") {
            e.removeAttribute(n);
            return;
          }
      }
      e.setAttribute(n, t);
    }
  }
  function rs(e, n, t) {
    if (t === null) e.removeAttribute(n);
    else {
      switch (typeof t) {
        case "undefined":
        case "function":
        case "symbol":
        case "boolean":
          e.removeAttribute(n);
          return;
      }
      e.setAttribute(n, t);
    }
  }
  function Pt(e, n, t, r) {
    if (r === null) e.removeAttribute(t);
    else {
      switch (typeof r) {
        case "undefined":
        case "function":
        case "symbol":
        case "boolean":
          e.removeAttribute(t);
          return;
      }
      e.setAttributeNS(n, t, r);
    }
  }
  function Ln(e) {
    switch (typeof e) {
      case "bigint":
      case "boolean":
      case "number":
      case "string":
      case "undefined":
        return e;
      case "object":
        return e;
      default:
        return "";
    }
  }
  function _c(e) {
    var n = e.type;
    return (e = e.nodeName) && e.toLowerCase() === "input" && (n === "checkbox" || n === "radio");
  }
  function ch(e, n, t) {
    var r = Object.getOwnPropertyDescriptor(e.constructor.prototype, n);
    if (!e.hasOwnProperty(n) && typeof r < "u" && typeof r.get == "function" && typeof r.set == "function") {
      var o = r.get, a = r.set;
      return Object.defineProperty(e, n, { configurable: !0, get: function() {
        return o.call(this);
      }, set: function(i) {
        t = "" + i, a.call(this, i);
      } }), Object.defineProperty(e, n, { enumerable: r.enumerable }), { getValue: function() {
        return t;
      }, setValue: function(i) {
        t = "" + i;
      }, stopTracking: function() {
        e._valueTracker = null, delete e[n];
      } };
    }
  }
  function Mi(e) {
    if (!e._valueTracker) {
      var n = _c(e) ? "checked" : "value";
      e._valueTracker = ch(e, n, "" + e[n]);
    }
  }
  function Sc(e) {
    if (!e) return !1;
    var n = e._valueTracker;
    if (!n) return !0;
    var t = n.getValue(), r = "";
    return e && (r = _c(e) ? e.checked ? "true" : "false" : e.value), e = r, e !== t ? (n.setValue(e), !0) : !1;
  }
  var dh = /[\n"\\]/g;
  function it(e) {
    return e.replace(dh, function(n) {
      return "\\" + n.charCodeAt(0).toString(16) + " ";
    });
  }
  function Oi(e, n, t, r, o, a, i, c) {
    e.name = "", i != null && typeof i != "function" && typeof i != "symbol" && typeof i != "boolean" ? e.type = i : e.removeAttribute("type"), n != null ? i === "number" ? (n === 0 && e.value === "" || e.value != n) && (e.value = "" + Ln(n)) : e.value !== "" + Ln(n) && (e.value = "" + Ln(n)) : i !== "submit" && i !== "reset" || e.removeAttribute("value"), n != null ? i === "number" && e.value == n ? ji(e, Ln(e.value)) : ji(e, Ln(n)) : t != null ? ji(e, Ln(t)) : r != null && e.removeAttribute("value"), o == null && a != null && (e.defaultChecked = !!a), o != null && (e.checked = o && typeof o != "function" && typeof o != "symbol"), c != null && typeof c != "function" && typeof c != "symbol" && typeof c != "boolean" ? e.name = "" + Ln(c) : e.removeAttribute("name");
  }
  function Cc(e, n, t, r, o, a, i, c) {
    if (a != null && typeof a != "function" && typeof a != "symbol" && typeof a != "boolean" && (e.type = a), n != null || t != null) {
      if (!(a !== "submit" && a !== "reset" || n != null)) {
        Mi(e);
        return;
      }
      t = t != null ? "" + Ln(t) : "", n = n != null ? "" + Ln(n) : t, c || n === e.value || (e.value = n), e.defaultValue = n;
    }
    r = r ?? o, r = typeof r != "function" && typeof r != "symbol" && !!r, e.checked = c ? e.checked : !!r, e.defaultChecked = !!r, i != null && typeof i != "function" && typeof i != "symbol" && typeof i != "boolean" && (e.name = i), Mi(e);
  }
  function ji(e, n) {
    e.defaultValue !== "" + n && (e.defaultValue = "" + n);
  }
  function vo(e, n, t, r) {
    if (e = e.options, n) {
      n = {};
      for (var o = 0; o < t.length; o++) n["$" + t[o]] = !0;
      for (t = 0; t < e.length; t++) o = n.hasOwnProperty("$" + e[t].value), e[t].selected !== o && (e[t].selected = o), o && r && (e[t].defaultSelected = !0);
    } else {
      for (t = "" + Ln(t), n = null, o = 0; o < e.length; o++) {
        if (e[o].value === t) {
          e[o].selected = !0, r && (e[o].defaultSelected = !0);
          return;
        }
        n !== null || e[o].disabled || (n = e[o]);
      }
      n !== null && (n.selected = !0);
    }
  }
  function xc(e, n, t) {
    if (n != null && (n = "" + Ln(n), n !== e.value && (e.value = n), t == null)) {
      e.defaultValue !== n && (e.defaultValue = n);
      return;
    }
    e.defaultValue = t != null ? "" + Ln(t) : "";
  }
  function Fc(e, n, t, r) {
    if (n == null) {
      if (r != null) {
        if (t != null) throw Error(u(92));
        if (Fe(r)) {
          if (1 < r.length) throw Error(u(93));
          r = r[0];
        }
        t = r;
      }
      t == null && (t = ""), n = t;
    }
    t = Ln(n), e.defaultValue = t, r = e.textContent, r === t && r !== "" && r !== null && (e.value = r), Mi(e);
  }
  function yo(e, n) {
    if (n) {
      var t = e.firstChild;
      if (t && t === e.lastChild && t.nodeType === 3) {
        t.nodeValue = n;
        return;
      }
    }
    e.textContent = n;
  }
  var fh = new Set("animationIterationCount aspectRatio borderImageOutset borderImageSlice borderImageWidth boxFlex boxFlexGroup boxOrdinalGroup columnCount columns flex flexGrow flexPositive flexShrink flexNegative flexOrder gridArea gridRow gridRowEnd gridRowSpan gridRowStart gridColumn gridColumnEnd gridColumnSpan gridColumnStart fontWeight lineClamp lineHeight opacity order orphans scale tabSize widows zIndex zoom fillOpacity floodOpacity stopOpacity strokeDasharray strokeDashoffset strokeMiterlimit strokeOpacity strokeWidth MozAnimationIterationCount MozBoxFlex MozBoxFlexGroup MozLineClamp msAnimationIterationCount msFlex msZoom msFlexGrow msFlexNegative msFlexOrder msFlexPositive msFlexShrink msGridColumn msGridColumnSpan msGridRow msGridRowSpan WebkitAnimationIterationCount WebkitBoxFlex WebKitBoxFlexGroup WebkitBoxOrdinalGroup WebkitColumnCount WebkitColumns WebkitFlex WebkitFlexGrow WebkitFlexPositive WebkitFlexShrink WebkitLineClamp".split(" "));
  function Dc(e, n, t) {
    var r = n.indexOf("--") === 0;
    t == null || typeof t == "boolean" || t === "" ? r ? e.setProperty(n, "") : n === "float" ? e.cssFloat = "" : e[n] = "" : r ? e.setProperty(n, t) : typeof t != "number" || t === 0 || fh.has(n) ? n === "float" ? e.cssFloat = t : e[n] = ("" + t).trim() : e[n] = t + "px";
  }
  function Nc(e, n, t) {
    if (n != null && typeof n != "object") throw Error(u(62));
    if (e = e.style, t != null) {
      for (var r in t) !t.hasOwnProperty(r) || n != null && n.hasOwnProperty(r) || (r.indexOf("--") === 0 ? e.setProperty(r, "") : r === "float" ? e.cssFloat = "" : e[r] = "", Ae = !0);
      for (var o in n) r = n[o], n.hasOwnProperty(o) && t[o] !== r && (Dc(e, o, r), Ae = !0);
    } else for (var a in n) n.hasOwnProperty(a) && Dc(e, a, n[a]);
  }
  function Ti(e) {
    if (e.indexOf("-") === -1) return !1;
    switch (e) {
      case "annotation-xml":
      case "color-profile":
      case "font-face":
      case "font-face-src":
      case "font-face-uri":
      case "font-face-format":
      case "font-face-name":
      case "missing-glyph":
        return !1;
      default:
        return !0;
    }
  }
  var ph = /* @__PURE__ */ new Map([["acceptCharset", "accept-charset"], ["htmlFor", "for"], ["httpEquiv", "http-equiv"], ["crossOrigin", "crossorigin"], ["accentHeight", "accent-height"], ["alignmentBaseline", "alignment-baseline"], ["arabicForm", "arabic-form"], ["baselineShift", "baseline-shift"], ["capHeight", "cap-height"], ["clipPath", "clip-path"], ["clipRule", "clip-rule"], ["colorInterpolation", "color-interpolation"], ["colorInterpolationFilters", "color-interpolation-filters"], ["colorProfile", "color-profile"], ["colorRendering", "color-rendering"], ["dominantBaseline", "dominant-baseline"], ["enableBackground", "enable-background"], ["fillOpacity", "fill-opacity"], ["fillRule", "fill-rule"], ["floodColor", "flood-color"], ["floodOpacity", "flood-opacity"], ["fontFamily", "font-family"], ["fontSize", "font-size"], ["fontSizeAdjust", "font-size-adjust"], ["fontStretch", "font-stretch"], ["fontStyle", "font-style"], ["fontVariant", "font-variant"], ["fontWeight", "font-weight"], ["glyphName", "glyph-name"], ["glyphOrientationHorizontal", "glyph-orientation-horizontal"], ["glyphOrientationVertical", "glyph-orientation-vertical"], ["horizAdvX", "horiz-adv-x"], ["horizOriginX", "horiz-origin-x"], ["imageRendering", "image-rendering"], ["letterSpacing", "letter-spacing"], ["lightingColor", "lighting-color"], ["markerEnd", "marker-end"], ["markerMid", "marker-mid"], ["markerStart", "marker-start"], ["maskType", "mask-type"], ["overlinePosition", "overline-position"], ["overlineThickness", "overline-thickness"], ["paintOrder", "paint-order"], ["panose-1", "panose-1"], ["pointerEvents", "pointer-events"], ["renderingIntent", "rendering-intent"], ["shapeRendering", "shape-rendering"], ["stopColor", "stop-color"], ["stopOpacity", "stop-opacity"], ["strikethroughPosition", "strikethrough-position"], ["strikethroughThickness", "strikethrough-thickness"], ["strokeDasharray", "stroke-dasharray"], ["strokeDashoffset", "stroke-dashoffset"], ["strokeLinecap", "stroke-linecap"], ["strokeLinejoin", "stroke-linejoin"], ["strokeMiterlimit", "stroke-miterlimit"], ["strokeOpacity", "stroke-opacity"], ["strokeWidth", "stroke-width"], ["textAnchor", "text-anchor"], ["textDecoration", "text-decoration"], ["textRendering", "text-rendering"], ["transformOrigin", "transform-origin"], ["underlinePosition", "underline-position"], ["underlineThickness", "underline-thickness"], ["unicodeBidi", "unicode-bidi"], ["unicodeRange", "unicode-range"], ["unitsPerEm", "units-per-em"], ["vAlphabetic", "v-alphabetic"], ["vHanging", "v-hanging"], ["vIdeographic", "v-ideographic"], ["vMathematical", "v-mathematical"], ["vectorEffect", "vector-effect"], ["vertAdvY", "vert-adv-y"], ["vertOriginX", "vert-origin-x"], ["vertOriginY", "vert-origin-y"], ["wordSpacing", "word-spacing"], ["writingMode", "writing-mode"], ["xmlnsXlink", "xmlns:xlink"], ["xHeight", "x-height"]]), mh = /^[\u0000-\u001F ]*j[\r\n\t]*a[\r\n\t]*v[\r\n\t]*a[\r\n\t]*s[\r\n\t]*c[\r\n\t]*r[\r\n\t]*i[\r\n\t]*p[\r\n\t]*t[\r\n\t]*:/i;
  function os(e) {
    return mh.test("" + e) ? "javascript:throw new Error('React has blocked a javascript: URL as a security precaution.')" : e;
  }
  function vt() {
  }
  var Li = null;
  function Ii(e) {
    return e = e.target || e.srcElement || window, e.correspondingUseElement && (e = e.correspondingUseElement), e.nodeType === 3 ? e.parentNode : e;
  }
  var bo = null, ko = null;
  function Ac(e) {
    var n = Ge(e);
    if (n && (e = n.stateNode)) {
      var t = e[pn] || null;
      e: switch (e = n.stateNode, n.type) {
        case "input":
          if (Oi(e, t.value, t.defaultValue, t.defaultValue, t.checked, t.defaultChecked, t.type, t.name), n = t.name, t.type === "radio" && n != null) {
            for (t = e; t.parentNode; ) t = t.parentNode;
            for (t = t.querySelectorAll('input[name="' + it("" + n) + '"][type="radio"]'), n = 0; n < t.length; n++) {
              var r = t[n];
              if (r !== e && r.form === e.form) {
                var o = r[pn] || null;
                if (!o) throw Error(u(90));
                Oi(r, o.value, o.defaultValue, o.defaultValue, o.checked, o.defaultChecked, o.type, o.name);
              }
            }
            for (n = 0; n < t.length; n++) r = t[n], r.form === e.form && Sc(r);
          }
          break e;
        case "textarea":
          xc(e, t.value, t.defaultValue);
          break e;
        case "select":
          n = t.value, n != null && vo(e, !!t.multiple, n, !1);
      }
    }
  }
  var Ri = !1;
  function Bc(e, n, t) {
    if (Ri) return e(n, t);
    Ri = !0;
    try {
      var r = e(n);
      return r;
    } finally {
      if (Ri = !1, (bo !== null || ko !== null) && (ri(), bo && (n = bo, e = ko, ko = bo = null, Ac(n), e))) for (n = 0; n < e.length; n++) Ac(e[n]);
    }
  }
  function sa(e, n) {
    var t = e.stateNode;
    if (t === null) return null;
    var r = t[pn] || null;
    if (r === null) return null;
    t = r[n];
    e: switch (n) {
      case "onClick":
      case "onClickCapture":
      case "onDoubleClick":
      case "onDoubleClickCapture":
      case "onMouseDown":
      case "onMouseDownCapture":
      case "onMouseMove":
      case "onMouseMoveCapture":
      case "onMouseUp":
      case "onMouseUpCapture":
      case "onMouseEnter":
        (r = !r.disabled) || (e = e.type, r = !(e === "button" || e === "input" || e === "select" || e === "textarea")), e = !r;
        break e;
      default:
        e = !1;
    }
    if (e) return null;
    if (t && typeof t != "function") throw Error(u(231, n, typeof t));
    return t;
  }
  var zt = !(typeof window > "u" || typeof window.document > "u" || typeof window.document.createElement > "u"), $i = !1;
  if (zt) try {
    var ia = {};
    Object.defineProperty(ia, "passive", { get: function() {
      $i = !0;
    } }), window.addEventListener("test", ia, ia), window.removeEventListener("test", ia, ia);
  } catch {
    $i = !1;
  }
  var er = null, Ui = null, as = null;
  function Pc() {
    if (as) return as;
    var e, n = Ui, t = n.length, r, o = "value" in er ? er.value : er.textContent, a = o.length;
    for (e = 0; e < t && n[e] === o[e]; e++) ;
    var i = t - e;
    for (r = 1; r <= i && n[t - r] === o[a - r]; r++) ;
    return as = o.slice(e, 1 < r ? 1 - r : void 0);
  }
  function ss(e) {
    var n = e.keyCode;
    return "charCode" in e ? (e = e.charCode, e === 0 && n === 13 && (e = 13)) : e = n, e === 10 && (e = 13), 32 <= e || e === 13 ? e : 0;
  }
  function is() {
    return !0;
  }
  function zc() {
    return !1;
  }
  function Cn(e) {
    function n(t, r, o, a, i) {
      this._reactName = t, this._targetInst = o, this.type = r, this.nativeEvent = a, this.target = i, this.currentTarget = null;
      for (var c in e) e.hasOwnProperty(c) && (t = e[c], this[c] = t ? t(a) : a[c]);
      return this.isDefaultPrevented = (a.defaultPrevented != null ? a.defaultPrevented : a.returnValue === !1) ? is : zc, this.isPropagationStopped = zc, this;
    }
    return M(n.prototype, { preventDefault: function() {
      this.defaultPrevented = !0;
      var t = this.nativeEvent;
      t && (t.preventDefault ? t.preventDefault() : typeof t.returnValue != "unknown" && (t.returnValue = !1), this.isDefaultPrevented = is);
    }, stopPropagation: function() {
      var t = this.nativeEvent;
      t && (t.stopPropagation ? t.stopPropagation() : typeof t.cancelBubble != "unknown" && (t.cancelBubble = !0), this.isPropagationStopped = is);
    }, persist: function() {
    }, isPersistent: is }), n;
  }
  var nr = { eventPhase: 0, bubbles: 0, cancelable: 0, timeStamp: function(e) {
    return e.timeStamp || Date.now();
  }, defaultPrevented: 0, isTrusted: 0 }, us = Cn(nr), ua = M({}, nr, { view: 0, detail: 0 }), hh = Cn(ua), qi, Vi, la, ls = M({}, ua, { screenX: 0, screenY: 0, clientX: 0, clientY: 0, pageX: 0, pageY: 0, ctrlKey: 0, shiftKey: 0, altKey: 0, metaKey: 0, getModifierState: Ki, button: 0, buttons: 0, relatedTarget: function(e) {
    return e.relatedTarget === void 0 ? e.fromElement === e.srcElement ? e.toElement : e.fromElement : e.relatedTarget;
  }, movementX: function(e) {
    return "movementX" in e ? e.movementX : (e !== la && (la && e.type === "mousemove" ? (qi = e.screenX - la.screenX, Vi = e.screenY - la.screenY) : Vi = qi = 0, la = e), qi);
  }, movementY: function(e) {
    return "movementY" in e ? e.movementY : Vi;
  } }), Mc = Cn(ls), gh = M({}, ls, { dataTransfer: 0 }), vh = Cn(gh), yh = M({}, ua, { relatedTarget: 0 }), Hi = Cn(yh), bh = M({}, nr, { animationName: 0, elapsedTime: 0, pseudoElement: 0 }), kh = Cn(bh), wh = M({}, nr, { clipboardData: function(e) {
    return "clipboardData" in e ? e.clipboardData : window.clipboardData;
  } }), Eh = Cn(wh), _h = M({}, nr, { data: 0 }), Oc = Cn(_h), Sh = { Esc: "Escape", Spacebar: " ", Left: "ArrowLeft", Up: "ArrowUp", Right: "ArrowRight", Down: "ArrowDown", Del: "Delete", Win: "OS", Menu: "ContextMenu", Apps: "ContextMenu", Scroll: "ScrollLock", MozPrintableKey: "Unidentified" }, Ch = { 8: "Backspace", 9: "Tab", 12: "Clear", 13: "Enter", 16: "Shift", 17: "Control", 18: "Alt", 19: "Pause", 20: "CapsLock", 27: "Escape", 32: " ", 33: "PageUp", 34: "PageDown", 35: "End", 36: "Home", 37: "ArrowLeft", 38: "ArrowUp", 39: "ArrowRight", 40: "ArrowDown", 45: "Insert", 46: "Delete", 112: "F1", 113: "F2", 114: "F3", 115: "F4", 116: "F5", 117: "F6", 118: "F7", 119: "F8", 120: "F9", 121: "F10", 122: "F11", 123: "F12", 144: "NumLock", 145: "ScrollLock", 224: "Meta" }, xh = { Alt: "altKey", Control: "ctrlKey", Meta: "metaKey", Shift: "shiftKey" };
  function Fh(e) {
    var n = this.nativeEvent;
    return n.getModifierState ? n.getModifierState(e) : (e = xh[e]) ? !!n[e] : !1;
  }
  function Ki() {
    return Fh;
  }
  var Dh = M({}, ua, { key: function(e) {
    if (e.key) {
      var n = Sh[e.key] || e.key;
      if (n !== "Unidentified") return n;
    }
    return e.type === "keypress" ? (e = ss(e), e === 13 ? "Enter" : String.fromCharCode(e)) : e.type === "keydown" || e.type === "keyup" ? Ch[e.keyCode] || "Unidentified" : "";
  }, code: 0, location: 0, ctrlKey: 0, shiftKey: 0, altKey: 0, metaKey: 0, repeat: 0, locale: 0, getModifierState: Ki, charCode: function(e) {
    return e.type === "keypress" ? ss(e) : 0;
  }, keyCode: function(e) {
    return e.type === "keydown" || e.type === "keyup" ? e.keyCode : 0;
  }, which: function(e) {
    return e.type === "keypress" ? ss(e) : e.type === "keydown" || e.type === "keyup" ? e.keyCode : 0;
  } }), Nh = Cn(Dh), Ah = M({}, ls, { pointerId: 0, width: 0, height: 0, pressure: 0, tangentialPressure: 0, tiltX: 0, tiltY: 0, twist: 0, pointerType: 0, isPrimary: 0 }), jc = Cn(Ah), Bh = M({}, nr, { submitter: 0 }), Ph = Cn(Bh), zh = M({}, ua, { touches: 0, targetTouches: 0, changedTouches: 0, altKey: 0, metaKey: 0, ctrlKey: 0, shiftKey: 0, getModifierState: Ki }), Mh = Cn(zh), Oh = M({}, nr, { propertyName: 0, elapsedTime: 0, pseudoElement: 0 }), jh = Cn(Oh), Th = M({}, ls, { deltaX: function(e) {
    return "deltaX" in e ? e.deltaX : "wheelDeltaX" in e ? -e.wheelDeltaX : 0;
  }, deltaY: function(e) {
    return "deltaY" in e ? e.deltaY : "wheelDeltaY" in e ? -e.wheelDeltaY : "wheelDelta" in e ? -e.wheelDelta : 0;
  }, deltaZ: 0, deltaMode: 0 }), Lh = Cn(Th), Ih = M({}, nr, { newState: 0, oldState: 0, source: 0 }), Rh = Cn(Ih), $h = [9, 13, 27, 32], Wi = zt && "CompositionEvent" in window, ca = null;
  zt && "documentMode" in document && (ca = document.documentMode);
  var Uh = zt && "TextEvent" in window && !ca, Tc = zt && (!Wi || ca && 8 < ca && 11 >= ca), Lc = " ", Ic = !1;
  function Rc(e, n) {
    switch (e) {
      case "keyup":
        return $h.indexOf(n.keyCode) !== -1;
      case "keydown":
        return n.keyCode !== 229;
      case "keypress":
      case "mousedown":
      case "focusout":
        return !0;
      default:
        return !1;
    }
  }
  function $c(e) {
    return e = e.detail, typeof e == "object" && "data" in e ? e.data : null;
  }
  var wo = !1;
  function qh(e, n) {
    switch (e) {
      case "compositionend":
        return $c(n);
      case "keypress":
        return n.which !== 32 ? null : (Ic = !0, Lc);
      case "textInput":
        return e = n.data, e === Lc && Ic ? null : e;
      default:
        return null;
    }
  }
  function Vh(e, n) {
    if (wo) return e === "compositionend" || !Wi && Rc(e, n) ? (e = Pc(), as = Ui = er = null, wo = !1, e) : null;
    switch (e) {
      case "paste":
        return null;
      case "keypress":
        if (!(n.ctrlKey || n.altKey || n.metaKey) || n.ctrlKey && n.altKey) {
          if (n.char && 1 < n.char.length) return n.char;
          if (n.which) return String.fromCharCode(n.which);
        }
        return null;
      case "compositionend":
        return Tc && n.locale !== "ko" ? null : n.data;
      default:
        return null;
    }
  }
  var Hh = { color: !0, date: !0, datetime: !0, "datetime-local": !0, email: !0, month: !0, number: !0, password: !0, range: !0, search: !0, tel: !0, text: !0, time: !0, url: !0, week: !0 };
  function Uc(e) {
    var n = e && e.nodeName && e.nodeName.toLowerCase();
    return n === "input" ? !!Hh[e.type] : n === "textarea";
  }
  function qc(e, n, t, r) {
    bo ? ko ? ko.push(r) : ko = [r] : bo = r, n = li(n, "onChange"), 0 < n.length && (t = new us("onChange", "change", null, t, r), e.push({ event: t, listeners: n }));
  }
  var da = null, fa = null;
  function Kh(e) {
    Bp(e, 0);
  }
  function cs(e) {
    var n = Pr(e);
    if (Sc(n)) return e;
  }
  function Vc(e, n) {
    if (e === "change") return n;
  }
  var Hc = !1;
  if (zt) {
    var Gi;
    if (zt) {
      var Qi = "oninput" in document;
      if (!Qi) {
        var Kc = document.createElement("div");
        Kc.setAttribute("oninput", "return;"), Qi = typeof Kc.oninput == "function";
      }
      Gi = Qi;
    } else Gi = !1;
    Hc = Gi && (!document.documentMode || 9 < document.documentMode);
  }
  function Wc() {
    da && (da.detachEvent("onpropertychange", Gc), fa = da = null);
  }
  function Gc(e) {
    if (e.propertyName === "value" && cs(fa)) {
      var n = [];
      qc(n, fa, e, Ii(e)), Bc(Kh, n);
    }
  }
  function Wh(e, n, t) {
    e === "focusin" ? (Wc(), da = n, fa = t, da.attachEvent("onpropertychange", Gc)) : e === "focusout" && Wc();
  }
  function Gh(e) {
    if (e === "selectionchange" || e === "keyup" || e === "keydown") return cs(fa);
  }
  function Qh(e, n) {
    if (e === "click") return cs(n);
  }
  function Yh(e, n) {
    if (e === "input" || e === "change") return cs(n);
  }
  function Xh(e, n) {
    return e === n && (e !== 0 || 1 / e === 1 / n) || e !== e && n !== n;
  }
  var In = typeof Object.is == "function" ? Object.is : Xh;
  function pa(e, n) {
    if (In(e, n)) return !0;
    if (typeof e != "object" || e === null || typeof n != "object" || n === null) return !1;
    var t = Object.keys(e), r = Object.keys(n);
    if (t.length !== r.length) return !1;
    for (r = 0; r < t.length; r++) {
      var o = t[r];
      if (!Nt.call(n, o) || !In(e[o], n[o])) return !1;
    }
    return !0;
  }
  function Yi(e) {
    if (e = e || (typeof document < "u" ? document : void 0), typeof e > "u") return null;
    try {
      return e.activeElement || e.body;
    } catch {
      return e.body;
    }
  }
  function Qc(e) {
    for (; e && e.firstChild; ) e = e.firstChild;
    return e;
  }
  function Yc(e, n) {
    var t = Qc(e);
    e = 0;
    for (var r; t; ) {
      if (t.nodeType === 3) {
        if (r = e + t.textContent.length, e <= n && r >= n) return { node: t, offset: n - e };
        e = r;
      }
      e: {
        for (; t; ) {
          if (t.nextSibling) {
            t = t.nextSibling;
            break e;
          }
          t = t.parentNode;
        }
        t = void 0;
      }
      t = Qc(t);
    }
  }
  function Xc(e, n) {
    return e && n ? e === n ? !0 : e && e.nodeType === 3 ? !1 : n && n.nodeType === 3 ? Xc(e, n.parentNode) : "contains" in e ? e.contains(n) : e.compareDocumentPosition ? !!(e.compareDocumentPosition(n) & 16) : !1 : !1;
  }
  function Jc(e) {
    e = e != null && e.ownerDocument != null && e.ownerDocument.defaultView != null ? e.ownerDocument.defaultView : window;
    for (var n = Yi(e.document); n instanceof e.HTMLIFrameElement; ) {
      try {
        var t = typeof n.contentWindow.location.href == "string";
      } catch {
        t = !1;
      }
      if (t) e = n.contentWindow;
      else break;
      n = Yi(e.document);
    }
    return n;
  }
  function Xi(e) {
    var n = e && e.nodeName && e.nodeName.toLowerCase();
    return n && (n === "input" && (e.type === "text" || e.type === "search" || e.type === "tel" || e.type === "url" || e.type === "password") || n === "textarea" || e.contentEditable === "true");
  }
  var Jh = zt && "documentMode" in document && 11 >= document.documentMode, Eo = null, Ji = null, ma = null, Zi = !1;
  function Zc(e, n, t) {
    var r = t.window === t ? t.document : t.nodeType === 9 ? t : t.ownerDocument;
    Zi || Eo == null || Eo !== Yi(r) || (r = Eo, "selectionStart" in r && Xi(r) ? r = { start: r.selectionStart, end: r.selectionEnd } : (r = (r.ownerDocument && r.ownerDocument.defaultView || window).getSelection(), r = { anchorNode: r.anchorNode, anchorOffset: r.anchorOffset, focusNode: r.focusNode, focusOffset: r.focusOffset }), ma && pa(ma, r) || (ma = r, r = li(Ji, "onSelect"), 0 < r.length && (n = new us("onSelect", "select", null, n, t), e.push({ event: n, listeners: r }), n.target = Eo)));
  }
  function Mr(e, n) {
    var t = {};
    return t[e.toLowerCase()] = n.toLowerCase(), t["Webkit" + e] = "webkit" + n, t["Moz" + e] = "moz" + n, t;
  }
  var _o = { animationend: Mr("Animation", "AnimationEnd"), animationiteration: Mr("Animation", "AnimationIteration"), animationstart: Mr("Animation", "AnimationStart"), transitionrun: Mr("Transition", "TransitionRun"), transitionstart: Mr("Transition", "TransitionStart"), transitioncancel: Mr("Transition", "TransitionCancel"), transitionend: Mr("Transition", "TransitionEnd") }, eu = {}, ed = {};
  zt && (ed = document.createElement("div").style, "AnimationEvent" in window || (delete _o.animationend.animation, delete _o.animationiteration.animation, delete _o.animationstart.animation), "TransitionEvent" in window || delete _o.transitionend.transition);
  function Or(e) {
    if (eu[e]) return eu[e];
    if (!_o[e]) return e;
    var n = _o[e], t;
    for (t in n) if (n.hasOwnProperty(t) && t in ed) return eu[e] = n[t];
    return e;
  }
  var nd = Or("animationend"), td = Or("animationiteration"), rd = Or("animationstart"), Zh = Or("transitionrun"), eg = Or("transitionstart"), ng = Or("transitioncancel"), od = Or("transitionend"), ad = /* @__PURE__ */ new Map(), nu = "abort auxClick beforeToggle cancel canPlay canPlayThrough click close contextMenu copy cut drag dragEnd dragEnter dragExit dragLeave dragOver dragStart drop durationChange emptied encrypted ended error fullscreenChange fullscreenError gotPointerCapture input invalid keyDown keyPress keyUp load loadedData loadedMetadata loadStart lostPointerCapture mouseDown mouseMove mouseOut mouseOver mouseUp paste pause play playing pointerCancel pointerDown pointerMove pointerOut pointerOver pointerUp progress rateChange reset resize seeked seeking stalled submit suspend timeUpdate touchCancel touchEnd touchStart volumeChange scroll toggle touchMove waiting wheel".split(" ");
  nu.push("scrollEnd");
  function ut(e, n) {
    ad.set(e, n), zr(n, [e]);
  }
  var tg = 0;
  function Mt(e, n) {
    if (e.name != null && e.name !== "auto") return e.name;
    if (n.autoName !== null) return n.autoName;
    e = ft.identifierPrefix;
    var t = tg++;
    return e = "_" + e + "t_" + t.toString(32) + "_", n.autoName = e;
  }
  function sd(e) {
    if (e == null || typeof e == "string") return e;
    var n = null, t = qo;
    if (t !== null) for (var r = 0; r < t.length; r++) {
      var o = e[t[r]];
      if (o != null) {
        if (o === "none") return "none";
        n = n == null ? o : n + (" " + o);
      }
    }
    return n ?? e.default;
  }
  function Ot(e, n) {
    return e = sd(e), n = sd(n), n == null ? e === "auto" ? null : e : n === "auto" ? null : n;
  }
  var ds = typeof reportError == "function" ? reportError : function(e) {
    if (typeof window == "object" && typeof window.ErrorEvent == "function") {
      var n = new window.ErrorEvent("error", { bubbles: !0, cancelable: !0, message: typeof e == "object" && e !== null && typeof e.message == "string" ? String(e.message) : String(e), error: e });
      if (!window.dispatchEvent(n)) return;
    } else if (typeof process == "object" && typeof process.emit == "function") {
      process.emit("uncaughtException", e);
      return;
    }
    console.error(e);
  }, Yn = [], So = 0, tu = 0;
  function fs() {
    for (var e = So, n = tu = So = 0; n < e; ) {
      var t = Yn[n];
      Yn[n++] = null;
      var r = Yn[n];
      Yn[n++] = null;
      var o = Yn[n];
      Yn[n++] = null;
      var a = Yn[n];
      if (Yn[n++] = null, r !== null && o !== null) {
        var i = r.pending;
        i === null ? o.next = o : (o.next = i.next, i.next = o), r.pending = o;
      }
      a !== 0 && id(t, o, a);
    }
  }
  function ps(e, n, t, r) {
    Yn[So++] = e, Yn[So++] = n, Yn[So++] = t, Yn[So++] = r, tu |= r, e.lanes |= r, e = e.alternate, e !== null && (e.lanes |= r);
  }
  function ru(e, n, t, r) {
    return ps(e, n, t, r), ms(e);
  }
  function jr(e, n) {
    return ps(e, null, null, n), ms(e);
  }
  function id(e, n, t) {
    e.lanes |= t;
    var r = e.alternate;
    r !== null && (r.lanes |= t);
    for (var o = !1, a = e.return; a !== null; ) a.childLanes |= t, r = a.alternate, r !== null && (r.childLanes |= t), a.tag === 22 && (e = a.stateNode, e === null || e._visibility & 1 || (o = !0)), e = a, a = a.return;
    return e.tag === 3 ? (a = e.stateNode, o && n !== null && (o = 31 - Sn(t), e = a.hiddenUpdates, r = e[o], r === null ? e[o] = [n] : r.push(n), n.lane = t | 536870912), a) : null;
  }
  function ms(e) {
    if (50 < ja) throw ja = 0, ti = null, Error(u(185));
    for (var n = e.return; n !== null; ) e = n, n = e.return;
    return e.tag === 3 ? e.stateNode : null;
  }
  var Co = {};
  function rg(e, n, t, r) {
    this.tag = e, this.key = t, this.sibling = this.child = this.return = this.stateNode = this.type = this.elementType = null, this.index = 0, this.refCleanup = this.ref = null, this.pendingProps = n, this.dependencies = this.memoizedState = this.updateQueue = this.memoizedProps = null, this.mode = r, this.subtreeFlags = this.flags = 0, this.deletions = null, this.childLanes = this.lanes = 0, this.alternate = null;
  }
  function Bn(e, n, t, r) {
    return new rg(e, n, t, r);
  }
  function ou(e) {
    return e = e.prototype, !(!e || !e.isReactComponent);
  }
  function jt(e, n) {
    var t = e.alternate;
    return t === null ? (t = Bn(e.tag, n, e.key, e.mode), t.elementType = e.elementType, t.type = e.type, t.stateNode = e.stateNode, t.alternate = e, e.alternate = t) : (t.pendingProps = n, t.type = e.type, t.flags = 0, t.subtreeFlags = 0, t.deletions = null), t.flags = e.flags & 1206910976, t.childLanes = e.childLanes, t.lanes = e.lanes, t.child = e.child, t.memoizedProps = e.memoizedProps, t.memoizedState = e.memoizedState, t.updateQueue = e.updateQueue, n = e.dependencies, t.dependencies = n === null ? null : { lanes: n.lanes, firstContext: n.firstContext }, t.sibling = e.sibling, t.index = e.index, t.ref = e.ref, t.refCleanup = e.refCleanup, t;
  }
  function ud(e, n) {
    e.flags &= 1206910978;
    var t = e.alternate;
    return t === null ? (e.childLanes = 0, e.lanes = n, e.child = null, e.subtreeFlags = 0, e.memoizedProps = null, e.memoizedState = null, e.updateQueue = null, e.dependencies = null, e.stateNode = null) : (e.childLanes = t.childLanes, e.lanes = t.lanes, e.child = t.child, e.subtreeFlags = 0, e.deletions = null, e.memoizedProps = t.memoizedProps, e.memoizedState = t.memoizedState, e.updateQueue = t.updateQueue, e.type = t.type, n = t.dependencies, e.dependencies = n === null ? null : { lanes: n.lanes, firstContext: n.firstContext }), e;
  }
  function hs(e, n, t, r, o, a) {
    var i = 0;
    if (r = e, typeof r == "function") ou(r) && (i = 1);
    else if (typeof r == "string") i = Bv(e, t, En.current) ? 26 : e === "html" || e === "head" || e === "body" ? 27 : 5;
    else e: switch (r) {
      case jn:
        return e = Bn(31, t, n, o), e.elementType = jn, e.lanes = a, e;
      case en:
        return Tr(t.children, o, a, n);
      case kn:
        i = 8, o |= 24;
        break;
      case An:
        return e = Bn(12, t, n, o | 2), e.elementType = An, e.lanes = a, e;
      case ne:
        return e = Bn(13, t, n, o), e.elementType = ne, e.lanes = a, e;
      case ee:
        return e = Bn(19, t, n, o), e.elementType = ee, e.lanes = a, e;
      case ot:
      case g:
        return e = o | 32, e = Bn(30, t, n, e), e.elementType = g, e.lanes = a, e.stateNode = { autoName: null, paired: null, clones: null, ref: null }, e;
      default:
        if (typeof r == "object" && r !== null) switch (r.$$typeof) {
          case Ke:
            i = 10;
            break e;
          case Dt:
            i = 9;
            break e;
          case I:
            i = 11;
            break e;
          case ze:
            i = 14;
            break e;
          case ce:
            i = 16, r = null;
            break e;
        }
        i = 29, t = Error(u(130, e === null ? "null" : typeof e, "")), r = null;
    }
    return n = Bn(i, t, n, o), n.elementType = e, n.type = r, n.lanes = a, n;
  }
  function Tr(e, n, t, r) {
    return e = Bn(7, e, r, n), e.lanes = t, e;
  }
  function au(e, n, t) {
    return e = Bn(6, e, null, n), e.lanes = t, e;
  }
  function ld(e) {
    var n = Bn(18, null, null, 0);
    return n.stateNode = e, n;
  }
  function su(e, n, t) {
    return n = Bn(4, e.children !== null ? e.children : [], e.key, n), n.lanes = t, n.stateNode = { containerInfo: e.containerInfo, pendingChildren: null, implementation: e.implementation }, n;
  }
  var cd = /* @__PURE__ */ new WeakMap();
  function Xn(e, n) {
    if (typeof e == "object" && e !== null) {
      var t = cd.get(e);
      return t !== void 0 ? t : (n = { value: e, source: n, stack: Qt(n) }, cd.set(e, n), n);
    }
    return { value: e, source: n, stack: Qt(n) };
  }
  var xo = [], Fo = 0, gs = null, ha = 0, Jn = [], Zn = 0, tr = null, yt = 1, bt = "";
  function Tt(e, n) {
    xo[Fo++] = ha, xo[Fo++] = gs, gs = e, ha = n;
  }
  function dd(e, n, t) {
    Jn[Zn++] = yt, Jn[Zn++] = bt, Jn[Zn++] = tr, tr = e;
    var r = yt;
    e = bt;
    var o = 32 - Sn(r) - 1;
    r &= ~(1 << o), t += 1;
    var a = 32 - Sn(n) + o;
    if (30 < a) {
      var i = o - o % 5;
      a = (r & (1 << i) - 1).toString(32), r >>= i, o -= i, yt = 1 << 32 - Sn(n) + o | t << o | r, bt = a + e;
    } else yt = 1 << a | t << o | r, bt = e;
  }
  function vs(e) {
    e.return !== null && (Tt(e, 1), dd(e, 1, 0));
  }
  function iu(e) {
    for (; e === gs; ) gs = xo[--Fo], xo[Fo] = null, ha = xo[--Fo], xo[Fo] = null;
    for (; e === tr; ) tr = Jn[--Zn], Jn[Zn] = null, bt = Jn[--Zn], Jn[Zn] = null, yt = Jn[--Zn], Jn[Zn] = null;
  }
  function fd(e, n) {
    Jn[Zn++] = yt, Jn[Zn++] = bt, Jn[Zn++] = tr, yt = n.id, bt = n.overflow, tr = e;
  }
  var cn = null, qe = null, ye = !1, rr = null, et = !1, uu = Error(u(519));
  function or(e) {
    var n = Error(u(418, 1 < arguments.length && arguments[1] !== void 0 && arguments[1] ? "text" : "HTML", ""));
    throw ga(Xn(n, e)), uu;
  }
  function pd(e) {
    var n = e.stateNode, t = e.type, r = e.memoizedProps;
    switch (n[nn] = e, n[pn] = r, t) {
      case "dialog":
        Ee("cancel", n), Ee("close", n);
        break;
      case "iframe":
      case "object":
      case "embed":
        Ee("load", n);
        break;
      case "video":
      case "audio":
        for (t = 0; t < La.length; t++) Ee(La[t], n);
        break;
      case "source":
        Ee("error", n);
        break;
      case "img":
      case "image":
      case "link":
        Ee("error", n), Ee("load", n);
        break;
      case "details":
        Ee("toggle", n);
        break;
      case "input":
        Ee("invalid", n), Cc(n, r.value, r.defaultValue, r.checked, r.defaultChecked, r.type, r.name, !0);
        break;
      case "select":
        Ee("invalid", n);
        break;
      case "textarea":
        Ee("invalid", n), Fc(n, r.value, r.defaultValue, r.children);
    }
    t = r.children, typeof t != "string" && typeof t != "number" && typeof t != "bigint" || n.textContent === "" + t || r.suppressHydrationWarning === !0 || Op(n.textContent, t) ? (r.popover != null && (Ee("beforetoggle", n), Ee("toggle", n)), r.onScroll != null && Ee("scroll", n), r.onScrollEnd != null && Ee("scrollend", n), r.onClick != null && (n.onclick = vt), n = !0) : n = !1, n || or(e, !0);
  }
  function ys(e) {
    for (cn = e.return; cn; ) switch (cn.tag) {
      case 5:
      case 31:
      case 13:
        et = !1;
        return;
      case 27:
      case 3:
        et = !0;
        return;
      default:
        cn = cn.return;
    }
  }
  function Do(e) {
    if (e !== cn) return !1;
    if (!ye) return ys(e), ye = !0, !1;
    var n = e.tag, t;
    if ((t = n !== 3 && n !== 27) && ((t = n === 5) && (t = e.type, t = !(t !== "form" && t !== "button") || Il(e.type, e.memoizedProps)), t = !t), t && qe && or(e), ys(e), n === 13) {
      if (e = e.memoizedState, e = e !== null ? e.dehydrated : null, !e) throw Error(u(317));
      qe = em(e);
    } else if (n === 31) {
      if (e = e.memoizedState, e = e !== null ? e.dehydrated : null, !e) throw Error(u(317));
      qe = em(e);
    } else n === 27 ? (n = qe, kr(e.type) ? (e = Gl, Gl = null, qe = e) : qe = n) : qe = cn ? tt(e.stateNode.nextSibling) : null;
    return !0;
  }
  function Lr() {
    qe = cn = null, ye = !1;
  }
  function lu() {
    var e = rr;
    return e !== null && (Mn === null ? Mn = e : Mn.push.apply(Mn, e), rr = null), e;
  }
  function ga(e) {
    rr === null ? rr = [e] : rr.push(e);
  }
  var cu = Kn(null), Ir = null, Lt = null;
  function ar(e, n, t) {
    Ie(cu, n._currentValue), n._currentValue = t;
  }
  function It(e) {
    e._currentValue = cu.current, Ye(cu);
  }
  function bs(e, n, t) {
    for (; e !== null; ) {
      var r = e.alternate;
      if ((e.childLanes & n) !== n ? (e.childLanes |= n, r !== null && (r.childLanes |= n)) : r !== null && (r.childLanes & n) !== n && (r.childLanes |= n), e === t) break;
      e = e.return;
    }
  }
  function du(e, n, t, r) {
    var o = e.child;
    for (o !== null && (o.return = e); o !== null; ) {
      var a = o.dependencies;
      if (a !== null) {
        var i = o.child;
        a = a.firstContext;
        e: for (; a !== null; ) {
          var c = a;
          a = o;
          for (var p = 0; p < n.length; p++) if (c.context === n[p]) {
            a.lanes |= t, c = a.alternate, c !== null && (c.lanes |= t), bs(a.return, t, e), r || (i = null);
            break e;
          }
          a = c.next;
        }
      } else if (o.tag === 18) {
        if (i = o.return, i === null) throw Error(u(341));
        i.lanes |= t, a = i.alternate, a !== null && (a.lanes |= t), bs(i, t, e), i = null;
      } else o.tag === 13 && o.memoizedState !== null && o.memoizedState.dehydrated === null ? (o.lanes |= t, i = o.alternate, i !== null && (i.lanes |= t), bs(o.return, t, e), i = o.child, i = i !== null ? i.sibling : null) : i = o.child;
      if (i !== null) i.return = o;
      else for (i = o; i !== null; ) {
        if (i === e) {
          i = null;
          break;
        }
        if (o = i.sibling, o !== null) {
          o.return = i.return, i = o;
          break;
        }
        i = i.return;
      }
      o = i;
    }
  }
  function Rr(e, n, t, r) {
    e = null;
    for (var o = n, a = !1; o !== null; ) {
      if (!a) {
        if ((o.flags & 524288) !== 0) a = !0;
        else if ((o.flags & 262144) !== 0) break;
      }
      if (o.tag === 10) {
        var i = o.alternate;
        if (i === null) throw Error(u(387));
        if (i = i.memoizedProps, i !== null) {
          var c = o.type;
          In(o.pendingProps.value, i.value) || (e !== null ? e.push(c) : e = [c]);
        }
      } else if (o === ro.current) {
        if (i = o.alternate, i === null) throw Error(u(387));
        i.memoizedState.memoizedState !== o.memoizedState.memoizedState && (e !== null ? e.push(Zo) : e = [Zo]);
      }
      o = o.return;
    }
    return e !== null && du(n, e, t, r), n.flags |= 262144, e !== null;
  }
  function ks(e) {
    for (e = e.firstContext; e !== null; ) {
      if (!In(e.context._currentValue, e.memoizedValue)) return !0;
      e = e.next;
    }
    return !1;
  }
  function $r(e) {
    Ir = e, Lt = null, e = e.dependencies, e !== null && (e.firstContext = null);
  }
  function mn(e) {
    return md(Ir, e);
  }
  function ws(e, n) {
    return Ir === null && $r(e), md(e, n);
  }
  function md(e, n) {
    var t = n._currentValue;
    if (n = { context: n, memoizedValue: t, next: null }, Lt === null) {
      if (e === null) throw Error(u(308));
      Lt = n, e.dependencies = { lanes: 0, firstContext: n }, e.flags |= 524288;
    } else Lt = Lt.next = n;
    return t;
  }
  var og = typeof AbortController < "u" ? AbortController : function() {
    var e = [], n = this.signal = { aborted: !1, addEventListener: function(t, r) {
      e.push(r);
    } };
    this.abort = function() {
      n.aborted = !0, e.forEach(function(t) {
        return t();
      });
    };
  }, ag = l.unstable_scheduleCallback, sg = l.unstable_NormalPriority, tn = { $$typeof: Ke, Consumer: null, Provider: null, _currentValue: null, _currentValue2: null, _threadCount: 0 };
  function fu() {
    return { controller: new og(), data: /* @__PURE__ */ new Map(), refCount: 0 };
  }
  function va(e) {
    e.refCount--, e.refCount === 0 && ag(sg, function() {
      e.controller.abort();
    });
  }
  function hd(e, n) {
    if ((e.pendingLanes & 4194048) !== 0) {
      var t = e.transitionTypes;
      for (t === null && (t = e.transitionTypes = []), e = 0; e < n.length; e++) {
        var r = n[e];
        t.indexOf(r) === -1 && t.push(r);
      }
    }
  }
  var ya = null;
  function ig(e) {
    var n = e.transitionTypes;
    return e.transitionTypes = null, n;
  }
  var ba = null, pu = 0, Ur = 0, No = null;
  function ug(e, n) {
    if (ba === null) {
      var t = ba = [];
      pu = 0, Ur = Al(), No = { status: "pending", value: void 0, then: function(r) {
        t.push(r);
      } };
    }
    return pu++, n.then(gd, gd), n;
  }
  function gd() {
    if (--pu === 0 && (ya = null, ba !== null)) {
      No !== null && (No.status = "fulfilled");
      var e = ba;
      ba = null, Ur = 0, No = null;
      for (var n = 0; n < e.length; n++) (0, e[n])();
    }
  }
  function lg(e, n) {
    var t = [], r = { status: "pending", value: null, reason: null, then: function(o) {
      t.push(o);
    } };
    return e.then(function() {
      r.status = "fulfilled", r.value = n;
      for (var o = 0; o < t.length; o++) (0, t[o])(n);
    }, function(o) {
      for (r.status = "rejected", r.reason = o, o = 0; o < t.length; o++) (0, t[o])(void 0);
    }), r;
  }
  var vd = U.S;
  U.S = function(e, n) {
    if (cp = wn(), typeof n == "object" && n !== null && typeof n.then == "function" && ug(e, n), ya !== null) for (var t = Wo; t !== null; ) hd(t, ya), t = t.next;
    if (t = e.types, t !== null) {
      for (var r = Wo; r !== null; ) hd(r, t), r = r.next;
      if (Ur !== 0) {
        r = ya, r === null && (r = ya = []);
        for (var o = 0; o < t.length; o++) {
          var a = t[o];
          r.indexOf(a) === -1 && r.push(a);
        }
      }
    }
    vd !== null && vd(e, n);
  };
  var qr = Kn(null);
  function mu() {
    var e = qr.current;
    return e !== null ? e : $e.pooledCache;
  }
  function Es(e, n) {
    n === null ? Ie(qr, qr.current) : Ie(qr, n.pool);
  }
  function yd() {
    var e = mu();
    return e === null ? null : { parent: tn._currentValue, pool: e };
  }
  var Ao = Error(u(460)), hu = Error(u(474)), _s = Error(u(542)), Ss = { then: function() {
  } };
  function bd(e) {
    return e = e.status, e === "fulfilled" || e === "rejected";
  }
  function kd(e, n, t) {
    switch (t = e[t], t === void 0 ? e.push(n) : t !== n && (n.then(vt, vt), n = t), n.status) {
      case "fulfilled":
        return n.value;
      case "rejected":
        throw e = n.reason, Ed(e), e === void 0 && !("reason" in n) ? Error(u(600)) : e;
      default:
        if (typeof n.status == "string") n.then(vt, vt);
        else {
          if (e = $e, e !== null && 100 < e.shellSuspendCounter) throw Error(u(482));
          e = n, e.status = "pending", e.then(function(r) {
            if (n.status === "pending") {
              var o = n;
              o.status = "fulfilled", o.value = r;
            }
          }, function(r) {
            if (n.status === "pending") {
              var o = n;
              o.status = "rejected", o.reason = r;
            }
          });
        }
        switch (n.status) {
          case "fulfilled":
            return n.value;
          case "rejected":
            throw e = n.reason, Ed(e), e;
        }
        throw Hr = n, Ao;
    }
  }
  function Vr(e) {
    try {
      var n = e._init;
      return n(e._payload);
    } catch (t) {
      throw t !== null && typeof t == "object" && typeof t.then == "function" ? (Hr = t, Ao) : t;
    }
  }
  var Hr = null;
  function wd() {
    if (Hr === null) throw Error(u(459));
    var e = Hr;
    return Hr = null, e;
  }
  function Ed(e) {
    if (e === Ao || e === _s) throw Error(u(483));
  }
  var Bo = null, ka = 0;
  function Cs(e) {
    var n = ka;
    return ka += 1, Bo === null && (Bo = []), kd(Bo, e, n);
  }
  function sr(e, n) {
    n = n.props.ref, e.ref = n !== void 0 ? n : null;
  }
  function xs(e, n) {
    throw n.$$typeof === W ? Error(u(525)) : (e = Object.prototype.toString.call(n), Error(u(31, e === "[object Object]" ? "object with keys {" + Object.keys(n).join(", ") + "}" : e)));
  }
  function _d(e) {
    function n(b, h) {
      if (e) {
        var _ = b.deletions;
        _ === null ? (b.deletions = [h], b.flags |= 16) : _.push(h);
      }
    }
    function t(b, h) {
      if (!e) return null;
      for (; h !== null; ) n(b, h), h = h.sibling;
      return null;
    }
    function r(b) {
      for (var h = /* @__PURE__ */ new Map(); b !== null; ) b.key === null ? h.set(b.index, b) : h.set(b.key, b), b = b.sibling;
      return h;
    }
    function o(b, h) {
      return b = jt(b, h), b.index = 0, b.sibling = null, b;
    }
    function a(b, h, _) {
      return b.index = _, e ? (_ = b.alternate, _ !== null ? (_ = _.index, _ < h ? (b.flags |= 2, h) : _) : (b.flags |= 134217730, h)) : (b.flags |= 1048576, h);
    }
    function i(b) {
      return e && b.alternate === null && (b.flags |= 134217730), b;
    }
    function c(b, h, _, N) {
      return h === null || h.tag !== 6 ? (h = au(_, b.mode, N), h.return = b, h) : (h = o(h, _), h.return = b, h);
    }
    function p(b, h, _, N) {
      var q = _.type;
      return q === en ? (b = x(b, h, _.props.children, N, _.key), sr(b, _), b) : h !== null && (h.elementType === q || typeof q == "object" && q !== null && q.$$typeof === ce && Vr(q) === h.type) ? (h = o(h, _.props), sr(h, _), h.return = b, h) : (h = hs(_.type, _.key, _.props, null, b.mode, N), sr(h, _), h.return = b, h);
    }
    function k(b, h, _, N) {
      return h === null || h.tag !== 4 || h.stateNode.containerInfo !== _.containerInfo || h.stateNode.implementation !== _.implementation ? (h = su(_, b.mode, N), h.return = b, h) : (h = o(h, _.children || []), h.return = b, h);
    }
    function x(b, h, _, N, q) {
      return h === null || h.tag !== 7 ? (h = Tr(_, b.mode, N, q), h.return = b, h) : (h = o(h, _), h.return = b, h);
    }
    function A(b, h, _) {
      if (typeof h == "string" && h !== "" || typeof h == "number" || typeof h == "bigint") return h = au("" + h, b.mode, _), h.return = b, h;
      if (typeof h == "object" && h !== null) {
        switch (h.$$typeof) {
          case Le:
            return _ = hs(h.type, h.key, h.props, null, b.mode, _), sr(_, h), _.return = b, _;
          case O:
            return h = su(h, b.mode, _), h.return = b, h;
          case ce:
            return h = Vr(h), A(b, h, _);
        }
        if (Fe(h) || Q(h)) return h = Tr(h, b.mode, _, null), h.return = b, h;
        if (typeof h.then == "function") return A(b, Cs(h), _);
        if (h.$$typeof === Ke) return A(b, ws(b, h), _);
        xs(b, h);
      }
      return null;
    }
    function v(b, h, _, N) {
      var q = h !== null ? h.key : null;
      if (typeof _ == "string" && _ !== "" || typeof _ == "number" || typeof _ == "bigint") return q !== null ? null : c(b, h, "" + _, N);
      if (typeof _ == "object" && _ !== null) {
        switch (_.$$typeof) {
          case Le:
            return _.key === q ? p(b, h, _, N) : null;
          case O:
            return _.key === q ? k(b, h, _, N) : null;
          case ce:
            return _ = Vr(_), v(b, h, _, N);
        }
        if (Fe(_) || Q(_)) return q !== null ? null : x(b, h, _, N, null);
        if (typeof _.then == "function") return v(b, h, Cs(_), N);
        if (_.$$typeof === Ke) return v(b, h, ws(b, _), N);
        xs(b, _);
      }
      return null;
    }
    function S(b, h, _, N, q) {
      if (typeof N == "string" && N !== "" || typeof N == "number" || typeof N == "bigint") return b = b.get(_) || null, c(h, b, "" + N, q);
      if (typeof N == "object" && N !== null) {
        switch (N.$$typeof) {
          case Le:
            return b = b.get(N.key === null ? _ : N.key) || null, p(h, b, N, q);
          case O:
            return b = b.get(N.key === null ? _ : N.key) || null, k(h, b, N, q);
          case ce:
            return N = Vr(N), S(b, h, _, N, q);
        }
        if (Fe(N) || Q(N)) return b = b.get(_) || null, x(h, b, N, q, null);
        if (typeof N.then == "function") return S(b, h, _, Cs(N), q);
        if (N.$$typeof === Ke) return S(b, h, _, ws(h, N), q);
        xs(h, N);
      }
      return null;
    }
    function L(b, h, _, N) {
      for (var q = null, xe = null, X = h, re = h = 0, an = null; X !== null && re < _.length; re++) {
        X.index > re ? (an = X, X = null) : an = X.sibling;
        var De = v(b, X, _[re], N);
        if (De === null) {
          X === null && (X = an);
          break;
        }
        e && X && De.alternate === null && n(b, X), h = a(De, h, re), xe === null ? q = De : xe.sibling = De, xe = De, X = an;
      }
      if (re === _.length) return t(b, X), ye && Tt(b, re), q;
      if (X === null) {
        for (; re < _.length; re++) X = A(b, _[re], N), X !== null && (h = a(X, h, re), xe === null ? q = X : xe.sibling = X, xe = X);
        return ye && Tt(b, re), q;
      }
      for (X = r(X); re < _.length; re++) an = S(X, b, re, _[re], N), an !== null && (e && (De = an.alternate, De !== null && X.delete(De.key === null ? re : De.key)), h = a(an, h, re), xe === null ? q = an : xe.sibling = an, xe = an);
      return e && X.forEach(function(Cr) {
        return n(b, Cr);
      }), ye && Tt(b, re), q;
    }
    function G(b, h, _, N) {
      if (_ == null) throw Error(u(151));
      for (var q = null, xe = null, X = h, re = h = 0, an = null, De = _.next(); X !== null && !De.done; re++, De = _.next()) {
        X.index > re ? (an = X, X = null) : an = X.sibling;
        var Cr = v(b, X, De.value, N);
        if (Cr === null) {
          X === null && (X = an);
          break;
        }
        e && X && Cr.alternate === null && n(b, X), h = a(Cr, h, re), xe === null ? q = Cr : xe.sibling = Cr, xe = Cr, X = an;
      }
      if (De.done) return t(b, X), ye && Tt(b, re), q;
      if (X === null) {
        for (; !De.done; re++, De = _.next()) De = A(b, De.value, N), De !== null && (h = a(De, h, re), xe === null ? q = De : xe.sibling = De, xe = De);
        return ye && Tt(b, re), q;
      }
      for (X = r(X); !De.done; re++, De = _.next()) De = S(X, b, re, De.value, N), De !== null && (e && (an = De.alternate, an !== null && X.delete(an.key === null ? re : an.key)), h = a(De, h, re), xe === null ? q = De : xe.sibling = De, xe = De);
      return e && X.forEach(function(qv) {
        return n(b, qv);
      }), ye && Tt(b, re), q;
    }
    function me(b, h, _, N) {
      if (typeof _ == "object" && _ !== null && _.type === en && _.key === null && _.props.ref === void 0 && (_ = _.props.children), typeof _ == "object" && _ !== null) {
        switch (_.$$typeof) {
          case Le:
            e: {
              for (var q = _.key; h !== null; ) {
                if (h.key === q) {
                  if (q = _.type, q === en) {
                    if (h.tag === 7) {
                      t(b, h.sibling), N = o(h, _.props.children), sr(N, _), N.return = b, b = N;
                      break e;
                    }
                  } else if (h.elementType === q || typeof q == "object" && q !== null && q.$$typeof === ce && Vr(q) === h.type) {
                    t(b, h.sibling), N = o(h, _.props), sr(N, _), N.return = b, b = N;
                    break e;
                  }
                  t(b, h);
                  break;
                } else n(b, h);
                h = h.sibling;
              }
              _.type === en ? (N = Tr(_.props.children, b.mode, N, _.key), sr(N, _), N.return = b, b = N) : (N = hs(_.type, _.key, _.props, null, b.mode, N), sr(N, _), N.return = b, b = N);
            }
            return i(b);
          case O:
            e: {
              for (q = _.key; h !== null; ) {
                if (h.key === q) if (h.tag === 4 && h.stateNode.containerInfo === _.containerInfo && h.stateNode.implementation === _.implementation) {
                  t(b, h.sibling), N = o(h, _.children || []), N.return = b, b = N;
                  break e;
                } else {
                  t(b, h);
                  break;
                }
                else n(b, h);
                h = h.sibling;
              }
              N = su(_, b.mode, N), N.return = b, b = N;
            }
            return i(b);
          case ce:
            return _ = Vr(_), me(b, h, _, N);
        }
        if (Fe(_)) return L(b, h, _, N);
        if (Q(_)) {
          if (q = Q(_), typeof q != "function") throw Error(u(150));
          return _ = q.call(_), G(b, h, _, N);
        }
        if (typeof _.then == "function") return me(b, h, Cs(_), N);
        if (_.$$typeof === Ke) return me(b, h, ws(b, _), N);
        xs(b, _);
      }
      return typeof _ == "string" && _ !== "" || typeof _ == "number" || typeof _ == "bigint" ? (_ = "" + _, h !== null && h.tag === 6 ? (t(b, h.sibling), N = o(h, _), N.return = b, b = N) : (t(b, h), N = au(_, b.mode, N), N.return = b, b = N), i(b)) : t(b, h);
    }
    return function(b, h, _, N) {
      try {
        ka = 0;
        var q = me(b, h, _, N);
        return Bo = null, q;
      } catch (X) {
        if (X === Ao || X === _s) throw X;
        var xe = Bn(29, X, null, b.mode);
        return xe.lanes = N, xe.return = b, xe;
      } finally {
      }
    };
  }
  var Kr = _d(!0), Sd = _d(!1), ir = !1;
  function gu(e) {
    e.updateQueue = { baseState: e.memoizedState, firstBaseUpdate: null, lastBaseUpdate: null, shared: { pending: null, lanes: 0, hiddenCallbacks: null }, callbacks: null };
  }
  function vu(e, n) {
    e = e.updateQueue, n.updateQueue === e && (n.updateQueue = { baseState: e.baseState, firstBaseUpdate: e.firstBaseUpdate, lastBaseUpdate: e.lastBaseUpdate, shared: e.shared, callbacks: null });
  }
  function ur(e) {
    return { lane: e, tag: 0, payload: null, callback: null, next: null };
  }
  function lr(e, n, t) {
    var r = e.updateQueue;
    if (r === null) return null;
    if (r = r.shared, (Be & 2) !== 0) {
      var o = r.pending;
      return o === null ? n.next = n : (n.next = o.next, o.next = n), r.pending = n, n = ms(e), id(e, null, t), n;
    }
    return ps(e, r, n, t), ms(e);
  }
  function wa(e, n, t) {
    if (n = n.updateQueue, n !== null && (n = n.shared, (t & 4194048) !== 0)) {
      var r = n.lanes;
      r &= e.pendingLanes, t |= r, n.lanes = t, es(e, t);
    }
  }
  function yu(e, n) {
    var t = e.updateQueue, r = e.alternate;
    if (r !== null && (r = r.updateQueue, t === r)) {
      var o = null, a = null;
      if (t = t.firstBaseUpdate, t !== null) {
        do {
          var i = { lane: t.lane, tag: t.tag, payload: t.payload, callback: null, next: null };
          a === null ? o = a = i : a = a.next = i, t = t.next;
        } while (t !== null);
        a === null ? o = a = n : a = a.next = n;
      } else o = a = n;
      t = { baseState: r.baseState, firstBaseUpdate: o, lastBaseUpdate: a, shared: r.shared, callbacks: r.callbacks }, e.updateQueue = t;
      return;
    }
    e = t.lastBaseUpdate, e === null ? t.firstBaseUpdate = n : e.next = n, t.lastBaseUpdate = n;
  }
  var bu = !1;
  function Ea() {
    if (bu) {
      var e = No;
      if (e !== null) throw e;
    }
  }
  function _a(e, n, t, r) {
    bu = !1;
    var o = e.updateQueue;
    ir = !1;
    var a = o.firstBaseUpdate, i = o.lastBaseUpdate, c = o.shared.pending;
    if (c !== null) {
      o.shared.pending = null;
      var p = c, k = p.next;
      p.next = null, i === null ? a = k : i.next = k, i = p;
      var x = e.alternate;
      x !== null && (x = x.updateQueue, c = x.lastBaseUpdate, c !== i && (c === null ? x.firstBaseUpdate = k : c.next = k, x.lastBaseUpdate = p));
    }
    if (a !== null) {
      var A = o.baseState;
      i = 0, x = k = p = null, c = a;
      do {
        var v = c.lane & -536870913, S = v !== c.lane;
        if (S ? (Ce & v) === v : (r & v) === v) {
          v !== 0 && v === Ur && (bu = !0), x !== null && (x = x.next = { lane: 0, tag: c.tag, payload: c.payload, callback: null, next: null });
          e: {
            var L = e, G = c;
            v = n;
            var me = t;
            switch (G.tag) {
              case 1:
                if (L = G.payload, typeof L == "function") {
                  A = L.call(me, A, v);
                  break e;
                }
                A = L;
                break e;
              case 3:
                L.flags = L.flags & -65537 | 128;
              case 0:
                if (L = G.payload, v = typeof L == "function" ? L.call(me, A, v) : L, v == null) break e;
                A = M({}, A, v);
                break e;
              case 2:
                ir = !0;
            }
          }
          v = c.callback, v !== null && (e.flags |= 64, S && (e.flags |= 8192), S = o.callbacks, S === null ? o.callbacks = [v] : S.push(v));
        } else S = { lane: v, tag: c.tag, payload: c.payload, callback: c.callback, next: null }, x === null ? (k = x = S, p = A) : x = x.next = S, i |= v;
        if (c = c.next, c === null) {
          if (c = o.shared.pending, c === null) break;
          S = c, c = S.next, S.next = null, o.lastBaseUpdate = S, o.shared.pending = null;
        }
      } while (!0);
      x === null && (p = A), o.baseState = p, o.firstBaseUpdate = k, o.lastBaseUpdate = x, a === null && (o.shared.lanes = 0), gr |= i, e.lanes = i, e.memoizedState = A;
    }
  }
  function Cd(e, n) {
    if (typeof e != "function") throw Error(u(191, e));
    e.call(n);
  }
  function xd(e, n) {
    var t = e.callbacks;
    if (t !== null) for (e.callbacks = null, e = 0; e < t.length; e++) Cd(t[e], n);
  }
  var cr = Kn(null), Fs = Kn(0);
  function Fd(e, n) {
    e = Vt, Ie(Fs, e), Ie(cr, n), Vt = e | n.baseLanes;
  }
  function ku() {
    Ie(Fs, Vt), Ie(cr, cr.current);
  }
  function wu() {
    Vt = Fs.current, Ye(cr), Ye(Fs);
  }
  var hn = Kn(null), xn = null;
  function dr(e) {
    var n = e.alternate;
    Ie(gn, gn.current & 1), Ie(hn, e), xn === null && (n === null || cr.current !== null || n.memoizedState !== null) && (xn = e);
  }
  function Eu(e) {
    Ie(gn, gn.current), Ie(hn, e), xn === null && (xn = e);
  }
  function Dd(e) {
    e.tag === 22 ? (Ie(gn, gn.current), Ie(hn, e), xn === null && (xn = e)) : fr();
  }
  function fr() {
    Ie(gn, gn.current), Ie(hn, hn.current);
  }
  function Rn(e) {
    Ye(hn), xn === e && (xn = null), Ye(gn);
  }
  var gn = Kn(0);
  function Sa(e, n) {
    Ie(hn, hn.current), Ie(gn, n);
  }
  function _u(e) {
    Ye(gn), Ye(hn), xn === e && (xn = null);
  }
  function Ds(e) {
    for (var n = e; n !== null; ) {
      if (n.tag === 13) {
        var t = n.memoizedState;
        if (t !== null && (t = t.dehydrated, t === null || Kl(t) || Wl(t))) return n;
      } else if (n.tag === 19 && n.memoizedProps.revealOrder !== "independent") {
        if ((n.flags & 128) !== 0) return n;
      } else if (n.child !== null) {
        n.child.return = n, n = n.child;
        continue;
      }
      if (n === e) break;
      for (; n.sibling === null; ) {
        if (n.return === null || n.return === e) return null;
        n = n.return;
      }
      n.sibling.return = n.return, n = n.sibling;
    }
    return null;
  }
  var Rt = 0, pe = null, Re = null, rn = null, Ns = !1, Po = !1, Wr = !1, As = 0, Ca = 0, zo = null, cg = 0;
  function Xe() {
    throw Error(u(321));
  }
  function Su(e, n) {
    if (n === null) return !1;
    for (var t = 0; t < n.length && t < e.length; t++) if (!In(e[t], n[t])) return !1;
    return !0;
  }
  function Cu(e, n, t, r, o, a) {
    return Rt = a, pe = n, n.memoizedState = null, n.updateQueue = null, n.lanes = 0, U.H = e === null || e.memoizedState === null ? ff : pf, Wr = !1, a = t(r, o), Wr = !1, Po && (a = Ad(n, t, r, o)), Nd(e), a;
  }
  function Nd(e) {
    U.H = Ts;
    var n = Re !== null && Re.next !== null;
    if (Rt = 0, rn = Re = pe = null, Ns = !1, Ca = 0, zo = null, n) throw Error(u(300));
    e === null || on || (e = e.dependencies, e !== null && ks(e) && (on = !0));
  }
  function Ad(e, n, t, r) {
    pe = e;
    var o = 0;
    do {
      if (Po && (zo = null), Ca = 0, Po = !1, 25 <= o) throw Error(u(301));
      if (o += 1, rn = Re = null, e.updateQueue != null) {
        var a = e.updateQueue;
        a.lastEffect = null, a.events = null, a.stores = null, a.memoCache != null && (a.memoCache.index = 0);
      }
      U.H = yg, a = n(t, r);
    } while (Po);
    return a;
  }
  function dg() {
    var e = U.H, n = e.useState()[0];
    return n = typeof n.then == "function" ? xa(n) : n, e = e.useState()[0], (Re !== null ? Re.memoizedState : null) !== e && (pe.flags |= 1024), n;
  }
  function xu() {
    var e = As !== 0;
    return As = 0, e;
  }
  function Fu(e, n, t) {
    n.updateQueue = e.updateQueue, n.flags &= -2053, e.lanes &= ~t;
  }
  function Du(e) {
    if (Ns) {
      for (e = e.memoizedState; e !== null; ) {
        var n = e.queue;
        n !== null && (n.pending = null), e = e.next;
      }
      Ns = !1;
    }
    Rt = 0, rn = Re = pe = null, Po = !1, Ca = As = 0, zo = null;
  }
  function Fn() {
    var e = { memoizedState: null, baseState: null, baseQueue: null, queue: null, next: null };
    return rn === null ? pe.memoizedState = rn = e : rn = rn.next = e, rn;
  }
  function Ze() {
    if (Re === null) {
      var e = pe.alternate;
      e = e !== null ? e.memoizedState : null;
    } else e = Re.next;
    var n = rn === null ? pe.memoizedState : rn.next;
    if (n !== null) rn = n, Re = e;
    else {
      if (e === null) throw pe.alternate === null ? Error(u(467)) : Error(u(310));
      Re = e, e = { memoizedState: Re.memoizedState, baseState: Re.baseState, baseQueue: Re.baseQueue, queue: Re.queue, next: null }, rn === null ? pe.memoizedState = rn = e : rn = rn.next = e;
    }
    return rn;
  }
  function Bs() {
    return { lastEffect: null, events: null, stores: null, memoCache: null };
  }
  function xa(e) {
    var n = Ca;
    return Ca += 1, zo === null && (zo = []), e = kd(zo, e, n), n = pe, (rn === null ? n.memoizedState : rn.next) === null && (n = n.alternate, U.H = n === null || n.memoizedState === null ? ff : pf), e;
  }
  function Ps(e) {
    if (e !== null && typeof e == "object") {
      if (typeof e.then == "function") return xa(e);
      if (e.$$typeof === z) return;
      if (e.$$typeof === Ke) return mn(e);
    }
    throw Error(u(438, String(e)));
  }
  function Nu(e) {
    var n = null, t = pe.updateQueue;
    if (t !== null && (n = t.memoCache), n == null) {
      var r = pe.alternate;
      r !== null && (r = r.updateQueue, r !== null && (r = r.memoCache, r != null && (n = { data: r.data.map(function(o) {
        return o.slice();
      }), index: 0 })));
    }
    if (n == null && (n = { data: [], index: 0 }), t === null && (t = Bs(), pe.updateQueue = t), t.memoCache = n, t = n.data[n.index], t === void 0) for (t = n.data[n.index] = Array(e), r = 0; r < e; r++) t[r] = ht;
    return n.index++, t;
  }
  function $t(e, n) {
    return typeof n == "function" ? n(e) : n;
  }
  function zs(e) {
    var n = Ze();
    return Au(n, Re, e);
  }
  function Au(e, n, t) {
    var r = e.queue;
    if (r === null) throw Error(u(311));
    r.lastRenderedReducer = t;
    var o = e.baseQueue, a = r.pending;
    if (a !== null) {
      if (o !== null) {
        var i = o.next;
        o.next = a.next, a.next = i;
      }
      n.baseQueue = o = a, r.pending = null;
    }
    if (a = e.baseState, o === null) e.memoizedState = a;
    else {
      n = o.next;
      var c = i = null, p = null, k = n, x = !1;
      do {
        var A = k.lane & -536870913;
        if (A !== k.lane ? (Ce & A) === A : (Rt & A) === A) {
          var v = k.revertLane;
          if (v === 0) p !== null && (p = p.next = { lane: 0, revertLane: 0, gesture: null, action: k.action, hasEagerState: k.hasEagerState, eagerState: k.eagerState, next: null }), A === Ur && (x = !0);
          else if ((Rt & v) === v) {
            k = k.next, v === Ur && (x = !0);
            continue;
          } else A = { lane: 0, revertLane: k.revertLane, gesture: null, action: k.action, hasEagerState: k.hasEagerState, eagerState: k.eagerState, next: null }, p === null ? (c = p = A, i = a) : p = p.next = A, pe.lanes |= v, gr |= v;
          A = k.action, Wr && t(a, A), a = k.hasEagerState ? k.eagerState : t(a, A);
        } else v = { lane: A, revertLane: k.revertLane, gesture: k.gesture, action: k.action, hasEagerState: k.hasEagerState, eagerState: k.eagerState, next: null }, p === null ? (c = p = v, i = a) : p = p.next = v, pe.lanes |= A, gr |= A;
        k = k.next;
      } while (k !== null && k !== n);
      if (p === null ? i = a : p.next = c, !In(a, e.memoizedState) && (on = !0, x && (t = No, t !== null))) throw t;
      e.memoizedState = a, e.baseState = i, e.baseQueue = p, r.lastRenderedState = a;
    }
    return o === null && (r.lanes = 0), [e.memoizedState, r.dispatch];
  }
  function Bu(e) {
    var n = Ze(), t = n.queue;
    if (t === null) throw Error(u(311));
    t.lastRenderedReducer = e;
    var r = t.dispatch, o = t.pending, a = n.memoizedState;
    if (o !== null) {
      t.pending = null;
      var i = o = o.next;
      do
        a = e(a, i.action), i = i.next;
      while (i !== o);
      In(a, n.memoizedState) || (on = !0), n.memoizedState = a, n.baseQueue === null && (n.baseState = a), t.lastRenderedState = a;
    }
    return [a, r];
  }
  function Bd(e, n, t) {
    var r = pe, o = Ze(), a = ye;
    if (a) {
      if (t === void 0) throw Error(u(407));
      t = t();
    } else t = n();
    var i = !In((Re || o).memoizedState, t);
    if (i && (o.memoizedState = t, on = !0), o = o.queue, Mu(Md.bind(null, r, o, e), [e]), e = o.getSnapshot !== n || i || rn !== null && (rn.memoizedState.tag & 1) !== 0, Mo(e ? 9 : 8, { destroy: void 0 }, zd.bind(null, r, o, t, n), null), e) {
      if (r.flags |= 2048, $e === null) throw Error(u(349));
      a || (Rt & 127) !== 0 || Pd(r, n, t);
    }
    return t;
  }
  function Pd(e, n, t) {
    e.flags |= 16384, e = { getSnapshot: n, value: t }, n = pe.updateQueue, n === null ? (n = Bs(), pe.updateQueue = n, n.stores = [e]) : (t = n.stores, t === null ? n.stores = [e] : t.push(e));
  }
  function zd(e, n, t, r) {
    n.value = t, n.getSnapshot = r, Od(n) && jd(e);
  }
  function Md(e, n, t) {
    return t(function() {
      Od(n) && jd(e);
    });
  }
  function Od(e) {
    var n = e.getSnapshot;
    e = e.value;
    try {
      var t = n();
      return !In(e, t);
    } catch {
      return !0;
    }
  }
  function jd(e) {
    var n = jr(e, 2);
    n !== null && On(n, e, 2);
  }
  function Pu(e) {
    var n = Fn();
    if (typeof e == "function") {
      var t = e;
      if (e = t(), Wr) {
        gt(!0);
        try {
          t();
        } finally {
          gt(!1);
        }
      }
    }
    return n.memoizedState = n.baseState = e, n.queue = { pending: null, lanes: 0, dispatch: null, lastRenderedReducer: $t, lastRenderedState: e }, n;
  }
  function Td(e, n, t, r) {
    return e.baseState = t, Au(e, Re, typeof r == "function" ? r : $t);
  }
  function fg(e, n, t, r, o) {
    if (js(e)) throw Error(u(485));
    if (e = n.action, e !== null) {
      var a = { payload: o, action: e, next: null, isTransition: !0, status: "pending", value: null, reason: null, listeners: [], then: function(i) {
        a.listeners.push(i);
      } };
      U.T !== null ? t(!0) : a.isTransition = !1, r(a), t = n.pending, t === null ? (a.next = n.pending = a, Ld(n, a)) : (a.next = t.next, n.pending = t.next = a);
    }
  }
  function Ld(e, n) {
    var t = n.action, r = n.payload, o = e.state;
    if (n.isTransition) {
      var a = U.T, i = {};
      i.types = a !== null ? a.types : null, U.T = i;
      try {
        var c = t(o, r), p = U.S;
        p !== null && p(i, c), Id(e, n, c);
      } catch (k) {
        zu(e, n, k);
      } finally {
        a !== null && i.types !== null && (a.types = i.types), U.T = a;
      }
    } else try {
      a = t(o, r), Id(e, n, a);
    } catch (k) {
      zu(e, n, k);
    }
  }
  function Id(e, n, t) {
    t !== null && typeof t == "object" && typeof t.then == "function" ? t.then(function(r) {
      Rd(e, n, r);
    }, function(r) {
      return zu(e, n, r);
    }) : Rd(e, n, t);
  }
  function Rd(e, n, t) {
    n.status = "fulfilled", n.value = t, $d(n), e.state = t, n = e.pending, n !== null && (t = n.next, t === n ? e.pending = null : (t = t.next, n.next = t, Ld(e, t)));
  }
  function zu(e, n, t) {
    var r = e.pending;
    if (e.pending = null, r !== null) {
      r = r.next;
      do
        n.status = "rejected", n.reason = t, $d(n), n = n.next;
      while (n !== r);
    }
    e.action = null;
  }
  function $d(e) {
    e = e.listeners;
    for (var n = 0; n < e.length; n++) (0, e[n])();
  }
  function Ud(e, n) {
    return n;
  }
  function qd(e, n) {
    if (ye) {
      var t = $e.formState;
      if (t !== null) {
        e: {
          var r = pe;
          if (ye) {
            if (qe) {
              n: {
                for (var o = qe, a = et; o.nodeType !== 8; ) {
                  if (!a) {
                    o = null;
                    break n;
                  }
                  if (o = tt(o.nextSibling), o === null) {
                    o = null;
                    break n;
                  }
                }
                a = o.data, o = a === "F!" || a === "F" ? o : null;
              }
              if (o) {
                qe = tt(o.nextSibling), r = o.data === "F!";
                break e;
              }
            }
            or(r);
          }
          r = !1;
        }
        r && (n = t[0]);
      }
    }
    return t = Fn(), t.memoizedState = t.baseState = n, r = { pending: null, lanes: 0, dispatch: null, lastRenderedReducer: Ud, lastRenderedState: n }, t.queue = r, t = lf.bind(null, pe, r), r.dispatch = t, r = Pu(!1), a = Iu.bind(null, pe, !1, r.queue), r = Fn(), o = { state: n, dispatch: null, action: e, pending: null }, r.queue = o, t = fg.bind(null, pe, o, a, t), o.dispatch = t, r.memoizedState = e, [n, t, !1];
  }
  function Vd(e) {
    var n = Ze();
    return Hd(n, Re, e);
  }
  function Hd(e, n, t) {
    if (n = Au(e, n, Ud)[0], e = zs($t)[0], typeof n == "object" && n !== null && typeof n.then == "function") try {
      var r = xa(n);
    } catch (i) {
      throw i === Ao ? _s : i;
    }
    else r = n;
    n = Ze();
    var o = n.queue, a = o.dispatch;
    return t !== n.memoizedState && (pe.flags |= 2048, Mo(9, { destroy: void 0 }, pg.bind(null, o, t), null)), [r, a, e];
  }
  function pg(e, n) {
    e.action = n;
  }
  function Kd(e) {
    var n = Ze(), t = Re;
    if (t !== null) return Hd(n, t, e);
    Ze(), n = n.memoizedState, t = Ze();
    var r = t.queue.dispatch;
    return t.memoizedState = e, [n, r, !1];
  }
  function Mo(e, n, t, r) {
    return e = { tag: e, create: t, deps: r, inst: n, next: null }, n = pe.updateQueue, n === null && (n = Bs(), pe.updateQueue = n), t = n.lastEffect, t === null ? n.lastEffect = e.next = e : (r = t.next, t.next = e, e.next = r, n.lastEffect = e), e;
  }
  function Wd() {
    return Ze().memoizedState;
  }
  function Ms(e, n, t, r) {
    var o = Fn();
    pe.flags |= e, o.memoizedState = Mo(1 | n, { destroy: void 0 }, t, r === void 0 ? null : r);
  }
  function Os(e, n, t, r) {
    var o = Ze();
    r = r === void 0 ? null : r;
    var a = o.memoizedState.inst;
    Re !== null && r !== null && Su(r, Re.memoizedState.deps) ? o.memoizedState = Mo(n, a, t, r) : (pe.flags |= e, o.memoizedState = Mo(1 | n, a, t, r));
  }
  function Gd(e, n) {
    Ms(8390656, 8, e, n);
  }
  function Mu(e, n) {
    Os(2048, 8, e, n);
  }
  function mg(e) {
    pe.flags |= 4;
    var n = pe.updateQueue;
    if (n === null) n = Bs(), pe.updateQueue = n, n.events = [e];
    else {
      var t = n.events;
      t === null ? n.events = [e] : t.push(e);
    }
  }
  function Qd(e) {
    var n = Ze().memoizedState;
    return mg({ ref: n, nextImpl: e }), function() {
      if ((Be & 2) !== 0) throw Error(u(440));
      return n.impl.apply(void 0, arguments);
    };
  }
  function Yd(e, n) {
    return Os(4, 2, e, n);
  }
  function Xd(e, n) {
    return Os(4, 4, e, n);
  }
  function Jd(e, n) {
    if (typeof n == "function") {
      e = e();
      var t = n(e);
      return function() {
        typeof t == "function" ? t() : n(null);
      };
    }
    if (n != null) return e = e(), n.current = e, function() {
      n.current = null;
    };
  }
  function Zd(e, n, t) {
    t = t != null ? t.concat([e]) : null, Os(4, 4, Jd.bind(null, n, e), t);
  }
  function Ou() {
  }
  function ef(e, n) {
    var t = Ze();
    n = n === void 0 ? null : n;
    var r = t.memoizedState;
    return n !== null && Su(n, r[1]) ? r[0] : (t.memoizedState = [e, n], e);
  }
  function nf(e, n) {
    var t = Ze();
    n = n === void 0 ? null : n;
    var r = t.memoizedState;
    if (n !== null && Su(n, r[1])) return r[0];
    if (r = e(), Wr) {
      gt(!0);
      try {
        e();
      } finally {
        gt(!1);
      }
    }
    return t.memoizedState = [r, n], r;
  }
  function ju(e, n, t) {
    return t === void 0 || (Rt & 1073741824) !== 0 && (Ce & 261930) === 0 ? e.memoizedState = n : (e.memoizedState = t, e = fp(), pe.lanes |= e, gr |= e, t);
  }
  function tf(e, n, t, r) {
    return In(t, n) ? t : cr.current !== null ? (e = ju(e, t, r), In(e, n) || (on = !0), e) : (Rt & 106) === 0 || (Rt & 1073741824) !== 0 && (Ce & 261930) === 0 ? (on = !0, e.memoizedState = t) : (e = fp(), pe.lanes |= e, gr |= e, n);
  }
  function rf(e, n, t, r, o) {
    var a = se.p;
    se.p = a !== 0 && 8 > a ? a : 8;
    var i = U.T, c = {};
    c.types = i !== null ? i.types : null, U.T = c, Iu(e, !1, n, t);
    try {
      var p = o(), k = U.S;
      if (k !== null && k(c, p), p !== null && typeof p == "object" && typeof p.then == "function") {
        var x = lg(p, r);
        Fa(e, n, x, Vn(e));
      } else Fa(e, n, r, Vn(e));
    } catch (A) {
      Fa(e, n, { then: function() {
      }, status: "rejected", reason: A }, Vn());
    } finally {
      se.p = a, i !== null && c.types !== null && (i.types = c.types), U.T = i;
    }
  }
  function hg() {
  }
  function Tu(e, n, t, r) {
    if (e.tag !== 5) throw Error(u(476));
    var o = of(e).queue;
    rf(e, o, n, Tn, t === null ? hg : function() {
      return af(e), t(r);
    });
  }
  function of(e) {
    var n = e.memoizedState;
    if (n !== null) return n;
    n = { memoizedState: Tn, baseState: Tn, baseQueue: null, queue: { pending: null, lanes: 0, dispatch: null, lastRenderedReducer: $t, lastRenderedState: Tn }, next: null };
    var t = {};
    return n.next = { memoizedState: t, baseState: t, baseQueue: null, queue: { pending: null, lanes: 0, dispatch: null, lastRenderedReducer: $t, lastRenderedState: t }, next: null }, e.memoizedState = n, e = e.alternate, e !== null && (e.memoizedState = n), n;
  }
  function af(e) {
    var n = of(e);
    n.next === null && (n = e.alternate.memoizedState), Fa(e, n.next.queue, {}, Vn());
  }
  function Lu() {
    return mn(Zo);
  }
  function sf() {
    return Ze().memoizedState;
  }
  function uf() {
    return Ze().memoizedState;
  }
  function gg(e) {
    for (var n = e.return; n !== null; ) {
      switch (n.tag) {
        case 24:
        case 3:
          var t = Vn();
          e = ur(t);
          var r = lr(n, e, t);
          r !== null && (On(r, n, t), wa(r, n, t)), n = { cache: fu() }, e.payload = n;
          return;
      }
      n = n.return;
    }
  }
  function vg(e, n, t) {
    var r = Vn();
    t = { lane: r, revertLane: 0, gesture: null, action: t, hasEagerState: !1, eagerState: null, next: null }, js(e) ? cf(n, t) : (t = ru(e, n, t, r), t !== null && (On(t, e, r), df(t, n, r)));
  }
  function lf(e, n, t) {
    var r = Vn();
    Fa(e, n, t, r);
  }
  function Fa(e, n, t, r) {
    var o = { lane: r, revertLane: 0, gesture: null, action: t, hasEagerState: !1, eagerState: null, next: null };
    if (js(e)) cf(n, o);
    else {
      var a = e.alternate;
      if (e.lanes === 0 && (a === null || a.lanes === 0) && (a = n.lastRenderedReducer, a !== null)) try {
        var i = n.lastRenderedState, c = a(i, t);
        if (o.hasEagerState = !0, o.eagerState = c, In(c, i)) return ps(e, n, o, 0), $e === null && fs(), !1;
      } catch {
      } finally {
      }
      if (t = ru(e, n, o, r), t !== null) return On(t, e, r), df(t, n, r), !0;
    }
    return !1;
  }
  function Iu(e, n, t, r) {
    if (r = { lane: 2, revertLane: Al(), gesture: null, action: r, hasEagerState: !1, eagerState: null, next: null }, js(e)) {
      if (n) throw Error(u(479));
    } else n = ru(e, t, r, 2), n !== null && On(n, e, 2);
  }
  function js(e) {
    var n = e.alternate;
    return e === pe || n !== null && n === pe;
  }
  function cf(e, n) {
    Po = Ns = !0;
    var t = e.pending;
    t === null ? n.next = n : (n.next = t.next, t.next = n), e.pending = n;
  }
  function df(e, n, t) {
    if ((t & 4194048) !== 0) {
      var r = n.lanes;
      r &= e.pendingLanes, t |= r, n.lanes = t, es(e, t);
    }
  }
  var Ts = { readContext: mn, use: Ps, useCallback: Xe, useContext: Xe, useEffect: Xe, useImperativeHandle: Xe, useLayoutEffect: Xe, useInsertionEffect: Xe, useMemo: Xe, useReducer: Xe, useRef: Xe, useState: Xe, useDebugValue: Xe, useDeferredValue: Xe, useTransition: Xe, useSyncExternalStore: Xe, useId: Xe, useHostTransitionStatus: Xe, useFormState: Xe, useActionState: Xe, useOptimistic: Xe, useMemoCache: Xe, useCacheRefresh: Xe, useEffectEvent: Xe }, ff = { readContext: mn, use: Ps, useCallback: function(e, n) {
    return Fn().memoizedState = [e, n === void 0 ? null : n], e;
  }, useContext: mn, useEffect: Gd, useImperativeHandle: function(e, n, t) {
    t = t != null ? t.concat([e]) : null, Ms(4194308, 4, Jd.bind(null, n, e), t);
  }, useLayoutEffect: function(e, n) {
    return Ms(4194308, 4, e, n);
  }, useInsertionEffect: function(e, n) {
    Ms(4, 2, e, n);
  }, useMemo: function(e, n) {
    var t = Fn();
    n = n === void 0 ? null : n;
    var r = e();
    if (Wr) {
      gt(!0);
      try {
        e();
      } finally {
        gt(!1);
      }
    }
    return t.memoizedState = [r, n], r;
  }, useReducer: function(e, n, t) {
    var r = Fn();
    if (t !== void 0) {
      var o = t(n);
      if (Wr) {
        gt(!0);
        try {
          t(n);
        } finally {
          gt(!1);
        }
      }
    } else o = n;
    return r.memoizedState = r.baseState = o, e = { pending: null, lanes: 0, dispatch: null, lastRenderedReducer: e, lastRenderedState: o }, r.queue = e, e = e.dispatch = vg.bind(null, pe, e), [r.memoizedState, e];
  }, useRef: function(e) {
    var n = Fn();
    return e = { current: e }, n.memoizedState = e;
  }, useState: function(e) {
    e = Pu(e);
    var n = e.queue, t = lf.bind(null, pe, n);
    return n.dispatch = t, [e.memoizedState, t];
  }, useDebugValue: Ou, useDeferredValue: function(e, n) {
    var t = Fn();
    return ju(t, e, n);
  }, useTransition: function() {
    var e = Pu(!1);
    return e = rf.bind(null, pe, e.queue, !0, !1), Fn().memoizedState = e, [!1, e];
  }, useSyncExternalStore: function(e, n, t) {
    var r = pe, o = Fn();
    if (ye) {
      if (t === void 0) throw Error(u(407));
      t = t();
    } else {
      if (t = n(), $e === null) throw Error(u(349));
      (Ce & 127) !== 0 || Pd(r, n, t);
    }
    o.memoizedState = t;
    var a = { value: t, getSnapshot: n };
    return o.queue = a, Gd(Md.bind(null, r, a, e), [e]), r.flags |= 2048, Mo(9, { destroy: void 0 }, zd.bind(null, r, a, t, n), null), t;
  }, useId: function() {
    var e = Fn(), n = $e.identifierPrefix;
    if (ye) {
      var t = bt, r = yt;
      t = (r & ~(1 << 32 - Sn(r) - 1)).toString(32) + t, n = "_" + n + "R_" + t, t = As++, 0 < t && (n += "H" + t.toString(32)), n += "_";
    } else t = cg++, n = "_" + n + "r_" + t.toString(32) + "_";
    return e.memoizedState = n;
  }, useHostTransitionStatus: Lu, useFormState: qd, useActionState: qd, useOptimistic: function(e) {
    var n = Fn();
    n.memoizedState = n.baseState = e;
    var t = { pending: null, lanes: 0, dispatch: null, lastRenderedReducer: null, lastRenderedState: null };
    return n.queue = t, n = Iu.bind(null, pe, !0, t), t.dispatch = n, [e, n];
  }, useMemoCache: Nu, useCacheRefresh: function() {
    return Fn().memoizedState = gg.bind(null, pe);
  }, useEffectEvent: function(e) {
    var n = Fn(), t = { impl: e };
    return n.memoizedState = t, function() {
      if ((Be & 2) !== 0) throw Error(u(440));
      return t.impl.apply(void 0, arguments);
    };
  } }, pf = { readContext: mn, use: Ps, useCallback: ef, useContext: mn, useEffect: Mu, useImperativeHandle: Zd, useInsertionEffect: Yd, useLayoutEffect: Xd, useMemo: nf, useReducer: zs, useRef: Wd, useState: function() {
    return zs($t);
  }, useDebugValue: Ou, useDeferredValue: function(e, n) {
    var t = Ze();
    return tf(t, Re.memoizedState, e, n);
  }, useTransition: function() {
    var e = zs($t)[0], n = Ze().memoizedState;
    return [typeof e == "boolean" ? e : xa(e), n];
  }, useSyncExternalStore: Bd, useId: sf, useHostTransitionStatus: Lu, useFormState: Vd, useActionState: Vd, useOptimistic: function(e, n) {
    var t = Ze();
    return Td(t, Re, e, n);
  }, useMemoCache: Nu, useCacheRefresh: uf, useEffectEvent: Qd }, yg = { readContext: mn, use: Ps, useCallback: ef, useContext: mn, useEffect: Mu, useImperativeHandle: Zd, useInsertionEffect: Yd, useLayoutEffect: Xd, useMemo: nf, useReducer: Bu, useRef: Wd, useState: function() {
    return Bu($t);
  }, useDebugValue: Ou, useDeferredValue: function(e, n) {
    var t = Ze();
    return Re === null ? ju(t, e, n) : tf(t, Re.memoizedState, e, n);
  }, useTransition: function() {
    var e = Bu($t)[0], n = Ze().memoizedState;
    return [typeof e == "boolean" ? e : xa(e), n];
  }, useSyncExternalStore: Bd, useId: sf, useHostTransitionStatus: Lu, useFormState: Kd, useActionState: Kd, useOptimistic: function(e, n) {
    var t = Ze();
    return Re !== null ? Td(t, Re, e, n) : (t.baseState = e, [e, t.queue.dispatch]);
  }, useMemoCache: Nu, useCacheRefresh: uf, useEffectEvent: Qd };
  function Ru(e, n, t, r) {
    n = e.memoizedState, t = t(r, n), t = t == null ? n : M({}, n, t), e.memoizedState = t, e.lanes === 0 && (e.updateQueue.baseState = t);
  }
  var $u = { enqueueSetState: function(e, n, t) {
    e = e._reactInternals;
    var r = Vn(), o = ur(r);
    o.payload = n, t != null && (o.callback = t), n = lr(e, o, r), n !== null && (On(n, e, r), wa(n, e, r));
  }, enqueueReplaceState: function(e, n, t) {
    e = e._reactInternals;
    var r = Vn(), o = ur(r);
    o.tag = 1, o.payload = n, t != null && (o.callback = t), n = lr(e, o, r), n !== null && (On(n, e, r), wa(n, e, r));
  }, enqueueForceUpdate: function(e, n) {
    e = e._reactInternals;
    var t = Vn(), r = ur(t);
    r.tag = 2, n != null && (r.callback = n), n = lr(e, r, t), n !== null && (On(n, e, t), wa(n, e, t));
  } };
  function mf(e, n, t, r, o, a, i) {
    return e = e.stateNode, typeof e.shouldComponentUpdate == "function" ? e.shouldComponentUpdate(r, a, i) : n.prototype && n.prototype.isPureReactComponent ? !pa(t, r) || !pa(o, a) : !0;
  }
  function hf(e, n, t, r) {
    e = n.state, typeof n.componentWillReceiveProps == "function" && n.componentWillReceiveProps(t, r), typeof n.UNSAFE_componentWillReceiveProps == "function" && n.UNSAFE_componentWillReceiveProps(t, r), n.state !== e && $u.enqueueReplaceState(n, n.state, null);
  }
  function Gr(e, n) {
    var t = n;
    if ("ref" in n) {
      t = {};
      for (var r in n) r !== "ref" && (t[r] = n[r]);
    }
    if (e = e.defaultProps) {
      t === n && (t = M({}, t));
      for (var o in e) t[o] === void 0 && (t[o] = e[o]);
    }
    return t;
  }
  function gf(e) {
    ds(e);
  }
  function vf(e) {
    console.error(e);
  }
  function yf(e) {
    ds(e);
  }
  function Ls(e, n) {
    try {
      var t = e.onUncaughtError;
      t(n.value, { componentStack: n.stack });
    } catch (r) {
      setTimeout(function() {
        throw r;
      });
    }
  }
  function bf(e, n, t) {
    try {
      var r = e.onCaughtError;
      r(t.value, { componentStack: t.stack, errorBoundary: n.tag === 1 ? n.stateNode : null });
    } catch (o) {
      setTimeout(function() {
        throw o;
      });
    }
  }
  function Uu(e, n, t) {
    return t = ur(t), t.tag = 3, t.payload = { element: null }, t.callback = function() {
      Ls(e, n);
    }, t;
  }
  function kf(e) {
    return e = ur(e), e.tag = 3, e;
  }
  function wf(e, n, t, r) {
    var o = t.type.getDerivedStateFromError;
    if (typeof o == "function") {
      var a = r.value;
      e.payload = function() {
        return o(a);
      }, e.callback = function() {
        bf(n, t, r);
      };
    }
    var i = t.stateNode;
    i !== null && typeof i.componentDidCatch == "function" && (e.callback = function() {
      bf(n, t, r), typeof o != "function" && (vr === null ? vr = /* @__PURE__ */ new Set([this]) : vr.add(this));
      var c = r.stack;
      this.componentDidCatch(r.value, { componentStack: c !== null ? c : "" });
    });
  }
  function bg(e, n, t, r, o) {
    if (t.flags |= 32768, r !== null && typeof r == "object" && typeof r.then == "function") {
      if (n = t.alternate, n !== null && Rr(n, t, o, !0), t = hn.current, t !== null) {
        switch (t.tag) {
          case 31:
          case 13:
          case 19:
            return xn === null ? oi() : t.alternate === null && Je === 0 && (Je = 3), t.flags &= -257, t.flags |= 65536, t.lanes = o, r === Ss ? t.flags |= 16384 : (n = t.updateQueue, n === null ? t.updateQueue = /* @__PURE__ */ new Set([r]) : n.add(r), Fl(e, r, o)), !1;
          case 22:
            return t.flags |= 65536, r === Ss ? t.flags |= 16384 : (n = t.updateQueue, n === null ? (n = { transitions: null, markerInstances: null, retryQueue: /* @__PURE__ */ new Set([r]) }, t.updateQueue = n) : (t = n.retryQueue, t === null ? n.retryQueue = /* @__PURE__ */ new Set([r]) : t.add(r)), Fl(e, r, o)), !1;
        }
        throw Error(u(435, t.tag));
      }
      return Fl(e, r, o), oi(), !1;
    }
    if (ye) return n = hn.current, n !== null ? ((n.flags & 65536) === 0 && (n.flags |= 256), n.flags |= 65536, n.lanes = o, r !== uu && (e = Error(u(422), { cause: r }), ga(Xn(e, t)))) : (r !== uu && (n = Error(u(423), { cause: r }), ga(Xn(n, t))), e = e.current.alternate, e.flags |= 65536, o &= -o, e.lanes |= o, r = Xn(r, t), o = Uu(e.stateNode, r, o), yu(e, o), Je !== 4 && (Je = 2)), !1;
    var a = Error(u(520), { cause: r });
    if (a = Xn(a, t), Oa === null ? Oa = [a] : Oa.push(a), Je !== 4 && (Je = 2), n === null) return !0;
    r = Xn(r, t), t = n;
    do {
      switch (t.tag) {
        case 3:
          return t.flags |= 65536, e = o & -o, t.lanes |= e, e = Uu(t.stateNode, r, e), yu(t, e), !1;
        case 1:
          if (n = t.type, a = t.stateNode, (t.flags & 128) === 0 && (typeof n.getDerivedStateFromError == "function" || a !== null && typeof a.componentDidCatch == "function" && (vr === null || !vr.has(a)))) return t.flags |= 65536, o &= -o, t.lanes |= o, o = kf(o), wf(o, e, t, r), yu(t, o), !1;
          break;
        case 22:
          if (t.memoizedState !== null) return t.flags |= 65536, !1;
      }
      t = t.return;
    } while (t !== null);
    return !1;
  }
  var qu = Error(u(461)), on = !1;
  function un(e, n, t, r) {
    n.child = e === null ? Sd(n, null, t, r) : Kr(n, e.child, t, r);
  }
  function Ef(e, n, t, r, o) {
    t = t.render;
    var a = n.ref;
    if ("ref" in r) {
      var i = {};
      for (var c in r) c !== "ref" && (i[c] = r[c]);
    } else i = r;
    return $r(n), r = Cu(e, n, t, i, a, o), c = xu(), e !== null && !on ? (Fu(e, n, o), Ut(e, n, o)) : (ye && c && vs(n), n.flags |= 1, un(e, n, r, o), n.child);
  }
  function _f(e, n, t, r, o) {
    if (e === null) {
      var a = t.type;
      return typeof a == "function" && !ou(a) && a.defaultProps === void 0 && t.compare === null ? (n.tag = 15, n.type = a, Sf(e, n, a, r, o)) : (e = hs(t.type, null, r, n, n.mode, o), e.ref = n.ref, e.return = n, n.child = e);
    }
    if (a = e.child, !Xu(e, o)) {
      var i = a.memoizedProps;
      if (t = t.compare, t = t !== null ? t : pa, t(i, r) && e.ref === n.ref) return Ut(e, n, o);
    }
    return n.flags |= 1, e = jt(a, r), e.ref = n.ref, e.return = n, n.child = e;
  }
  function Sf(e, n, t, r, o) {
    if (e !== null) {
      var a = e.memoizedProps;
      if (pa(a, r) && e.ref === n.ref) if (on = !1, n.pendingProps = r = a, Xu(e, o)) (e.flags & 131072) !== 0 && (on = !0);
      else return n.lanes = e.lanes, Ut(e, n, o);
    }
    return Vu(e, n, t, r, o);
  }
  function Cf(e, n, t, r) {
    var o = r.children, a = e !== null ? e.memoizedState : null;
    if (e === null && n.stateNode === null && (n.stateNode = { _visibility: 1, _pendingMarkers: null, _retryCache: null, _transitions: null }), r.mode === "hidden") {
      if ((n.flags & 128) !== 0) {
        if (a = a !== null ? a.baseLanes | t : t, e !== null) {
          for (r = n.child = e.child, o = 0; r !== null; ) o = o | r.lanes | r.childLanes, r = r.sibling;
          r = o & ~a;
        } else r = 0, n.child = null;
        return xf(e, n, a, t, r);
      }
      if ((t & 536870912) !== 0) n.memoizedState = { baseLanes: 0, cachePool: null }, e !== null && Es(n, a !== null ? a.cachePool : null), a !== null ? Fd(n, a) : ku(), Dd(n);
      else return r = n.lanes = 536870912, xf(e, n, a !== null ? a.baseLanes | t : t, t, r);
    } else a !== null ? (Es(n, a.cachePool), Fd(n, a), fr(), n.memoizedState = null) : (e !== null && Es(n, null), ku(), fr());
    return un(e, n, o, t), n.child;
  }
  function Da(e, n) {
    return e !== null && e.tag === 22 || n.stateNode !== null || (n.stateNode = { _visibility: 1, _pendingMarkers: null, _retryCache: null, _transitions: null }), n.sibling;
  }
  function xf(e, n, t, r, o) {
    var a = mu();
    return a = a === null ? null : { parent: tn._currentValue, pool: a }, n.memoizedState = { baseLanes: t, cachePool: a }, e !== null && Es(n, null), ku(), Dd(n), e !== null && Rr(e, n, r, !0), n.childLanes = o, null;
  }
  function Is(e, n) {
    return n = Rs({ mode: n.mode, children: n.children }, e.mode), n.ref = e.ref, e.child = n, n.return = e, n;
  }
  function Ff(e, n, t) {
    return Kr(n, e.child, null, t), e = Is(n, n.pendingProps), e.flags |= 2, Rn(n), n.memoizedState = null, e;
  }
  function kg(e, n, t) {
    var r = n.pendingProps, o = (n.flags & 128) !== 0;
    if (n.flags &= -129, e === null) {
      if (ye) {
        if (r.mode === "hidden") return e = Is(n, r), n.lanes = 536870912, e.memoizedState = { baseLanes: 0, cachePool: null }, Da(null, e);
        if (Eu(n), (e = qe) ? (e = Zp(e, et), e = e !== null && e.data === "&" ? e : null, e !== null && (n.memoizedState = { dehydrated: e, treeContext: tr !== null ? { id: yt, overflow: bt } : null, retryLane: 536870912, hydrationErrors: null }, t = ld(e), t.return = n, n.child = t, cn = n, qe = null)) : e = null, e === null) throw or(n);
        return n.lanes = 536870912, null;
      }
      return Is(n, r);
    }
    var a = e.memoizedState;
    if (a !== null) {
      var i = a.dehydrated;
      if (Eu(n), o) if (n.flags & 256) n.flags &= -257, n = Ff(e, n, t);
      else if (n.memoizedState !== null) n.child = e.child, n.flags |= 128, n = null;
      else throw Error(u(558));
      else if (on || Rr(e, n, t, !1), o = (t & e.childLanes) !== 0, on || o) {
        if (cr.current === null) {
          if (r = $e, r !== null && (i = ns(r, t), i !== 0 && i !== a.retryLane)) throw a.retryLane = i, jr(e, i), On(r, e, i), qu;
          oi();
        }
        n = Ff(e, n, t);
      } else e = a.treeContext, qe = tt(i.nextSibling), cn = n, ye = !0, rr = null, et = !1, e !== null && fd(n, e), n = Is(n, r), n.flags |= 134221824;
      return n;
    }
    return e = jt(e.child, { mode: r.mode, children: r.children }), e.ref = n.ref, n.child = e, e.return = n, e;
  }
  function Oo(e, n) {
    var t = n.ref;
    if (t === null) e !== null && e.ref !== null && (n.flags |= 4194816);
    else {
      if (typeof t != "function" && typeof t != "object") throw Error(u(284));
      (e === null || e.ref !== t) && (n.flags |= 4194816);
    }
  }
  function Vu(e, n, t, r, o) {
    return $r(n), t = Cu(e, n, t, r, void 0, o), r = xu(), e !== null && !on ? (Fu(e, n, o), Ut(e, n, o)) : (ye && r && vs(n), n.flags |= 1, un(e, n, t, o), n.child);
  }
  function Df(e, n, t, r, o, a) {
    return $r(n), n.updateQueue = null, t = Ad(n, r, t, o), Nd(e), r = xu(), e !== null && !on ? (Fu(e, n, a), Ut(e, n, a)) : (ye && r && vs(n), n.flags |= 1, un(e, n, t, a), n.child);
  }
  function Nf(e, n, t, r, o) {
    if ($r(n), n.stateNode === null) {
      var a = Co, i = t.contextType;
      typeof i == "object" && i !== null && (a = mn(i)), a = new t(r, a), n.memoizedState = a.state !== null && a.state !== void 0 ? a.state : null, a.updater = $u, n.stateNode = a, a._reactInternals = n, a = n.stateNode, a.props = r, a.state = n.memoizedState, a.refs = {}, gu(n), i = t.contextType, a.context = typeof i == "object" && i !== null ? mn(i) : Co, a.state = n.memoizedState, i = t.getDerivedStateFromProps, typeof i == "function" && (Ru(n, t, i, r), a.state = n.memoizedState), typeof t.getDerivedStateFromProps == "function" || typeof a.getSnapshotBeforeUpdate == "function" || typeof a.UNSAFE_componentWillMount != "function" && typeof a.componentWillMount != "function" || (i = a.state, typeof a.componentWillMount == "function" && a.componentWillMount(), typeof a.UNSAFE_componentWillMount == "function" && a.UNSAFE_componentWillMount(), i !== a.state && $u.enqueueReplaceState(a, a.state, null), _a(n, r, a, o), Ea(), a.state = n.memoizedState), typeof a.componentDidMount == "function" && (n.flags |= 4194308), r = !0;
    } else if (e === null) {
      a = n.stateNode;
      var c = n.memoizedProps, p = Gr(t, c);
      a.props = p;
      var k = a.context, x = t.contextType;
      i = Co, typeof x == "object" && x !== null && (i = mn(x));
      var A = t.getDerivedStateFromProps;
      x = typeof A == "function" || typeof a.getSnapshotBeforeUpdate == "function", c = n.pendingProps !== c, x || typeof a.UNSAFE_componentWillReceiveProps != "function" && typeof a.componentWillReceiveProps != "function" || (c || k !== i) && hf(n, a, r, i), ir = !1;
      var v = n.memoizedState;
      a.state = v, _a(n, r, a, o), Ea(), k = n.memoizedState, c || v !== k || ir ? (typeof A == "function" && (Ru(n, t, A, r), k = n.memoizedState), (p = ir || mf(n, t, p, r, v, k, i)) ? (x || typeof a.UNSAFE_componentWillMount != "function" && typeof a.componentWillMount != "function" || (typeof a.componentWillMount == "function" && a.componentWillMount(), typeof a.UNSAFE_componentWillMount == "function" && a.UNSAFE_componentWillMount()), typeof a.componentDidMount == "function" && (n.flags |= 4194308)) : (typeof a.componentDidMount == "function" && (n.flags |= 4194308), n.memoizedProps = r, n.memoizedState = k), a.props = r, a.state = k, a.context = i, r = p) : (typeof a.componentDidMount == "function" && (n.flags |= 4194308), r = !1);
    } else {
      a = n.stateNode, vu(e, n), i = n.memoizedProps, x = Gr(t, i), a.props = x, A = n.pendingProps, v = a.context, k = t.contextType, p = Co, typeof k == "object" && k !== null && (p = mn(k)), c = t.getDerivedStateFromProps, (k = typeof c == "function" || typeof a.getSnapshotBeforeUpdate == "function") || typeof a.UNSAFE_componentWillReceiveProps != "function" && typeof a.componentWillReceiveProps != "function" || (i !== A || v !== p) && hf(n, a, r, p), ir = !1, v = n.memoizedState, a.state = v, _a(n, r, a, o), Ea();
      var S = n.memoizedState;
      i !== A || v !== S || ir || e !== null && e.dependencies !== null && ks(e.dependencies) ? (typeof c == "function" && (Ru(n, t, c, r), S = n.memoizedState), (x = ir || mf(n, t, x, r, v, S, p) || e !== null && e.dependencies !== null && ks(e.dependencies)) ? (k || typeof a.UNSAFE_componentWillUpdate != "function" && typeof a.componentWillUpdate != "function" || (typeof a.componentWillUpdate == "function" && a.componentWillUpdate(r, S, p), typeof a.UNSAFE_componentWillUpdate == "function" && a.UNSAFE_componentWillUpdate(r, S, p)), typeof a.componentDidUpdate == "function" && (n.flags |= 4), typeof a.getSnapshotBeforeUpdate == "function" && (n.flags |= 1024)) : (typeof a.componentDidUpdate != "function" || i === e.memoizedProps && v === e.memoizedState || (n.flags |= 4), typeof a.getSnapshotBeforeUpdate != "function" || i === e.memoizedProps && v === e.memoizedState || (n.flags |= 1024), n.memoizedProps = r, n.memoizedState = S), a.props = r, a.state = S, a.context = p, r = x) : (typeof a.componentDidUpdate != "function" || i === e.memoizedProps && v === e.memoizedState || (n.flags |= 4), typeof a.getSnapshotBeforeUpdate != "function" || i === e.memoizedProps && v === e.memoizedState || (n.flags |= 1024), r = !1);
    }
    return a = r, Oo(e, n), r = (n.flags & 128) !== 0, a || r ? (a = n.stateNode, t = r && typeof t.getDerivedStateFromError != "function" ? null : a.render(), n.flags |= 1, e !== null && r ? (n.child = Kr(n, e.child, null, o), n.child = Kr(n, null, t, o)) : un(e, n, t, o), n.memoizedState = a.state, e = n.child) : e = Ut(e, n, o), e;
  }
  function Af(e, n, t, r) {
    return Lr(), n.flags |= 256, un(e, n, t, r), n.child;
  }
  var Hu = { dehydrated: null, treeContext: null, retryLane: 0, hydrationErrors: null };
  function Ku(e) {
    return { baseLanes: e, cachePool: yd() };
  }
  function Wu(e, n, t) {
    return e = e !== null ? e.childLanes & ~t : 0, n && (e |= qn), e;
  }
  function Bf(e, n, t) {
    var r = n.pendingProps, o = !1, a = (n.flags & 128) !== 0, i;
    if ((i = a) || (i = e !== null && e.memoizedState === null ? !1 : (gn.current & 2) !== 0), i && (o = !0, n.flags &= -129), i = (n.flags & 32) !== 0, n.flags &= -33, e === null) {
      if (ye) {
        if (o ? dr(n) : fr(), (e = qe) ? (e = Zp(e, et), e = e !== null && e.data !== "&" ? e : null, e !== null && (n.memoizedState = { dehydrated: e, treeContext: tr !== null ? { id: yt, overflow: bt } : null, retryLane: 536870912, hydrationErrors: null }, t = ld(e), t.return = n, n.child = t, cn = n, qe = null)) : e = null, e === null) throw or(n);
        return Wl(e) ? n.lanes = 32 : n.lanes = 536870912, null;
      }
      return a = r.children, r = r.fallback, o ? (fr(), o = n.mode, a = Rs({ mode: "hidden", children: a }, o), r = Tr(r, o, t, null), a.return = n, r.return = n, a.sibling = r, n.child = a, r = n.child, r.memoizedState = Ku(t), r.childLanes = Wu(e, i, t), n.memoizedState = Hu, Da(null, r)) : (dr(n), Gu(n, a));
    }
    var c = e.memoizedState;
    if (c !== null) {
      var p = c.dehydrated;
      if (p !== null) return wg(e, n, a, i, r, p, c, t);
    }
    return o ? (fr(), o = r.fallback, a = n.mode, c = e.child, p = c.sibling, r = jt(c, { mode: "hidden", children: r.children }), r.subtreeFlags = c.subtreeFlags & 1206910976, p !== null ? o = jt(p, o) : (o = Tr(o, a, t, null), o.flags |= 2), o.return = n, r.return = n, r.sibling = o, n.child = r, Da(null, r), r = n.child, o = e.child.memoizedState, o === null ? o = Ku(t) : (a = o.cachePool, a !== null ? (c = tn._currentValue, a = a.parent !== c ? { parent: c, pool: c } : a) : a = yd(), o = { baseLanes: o.baseLanes | t, cachePool: a }), r.memoizedState = o, r.childLanes = Wu(e, i, t), n.memoizedState = Hu, Da(e.child, r)) : (dr(n), t = e.child, e = t.sibling, t = jt(t, { mode: "visible", children: r.children }), t.return = n, t.sibling = null, e !== null && (i = n.deletions, i === null ? (n.deletions = [e], n.flags |= 16) : i.push(e)), n.child = t, n.memoizedState = null, t);
  }
  function Gu(e, n) {
    return n = Rs({ mode: "visible", children: n }, e.mode), n.return = e, e.child = n;
  }
  function Rs(e, n) {
    return e = Bn(22, e, null, n), e.lanes = 0, e;
  }
  function $s(e, n, t) {
    return Kr(n, e.child, null, t), e = Gu(n, n.pendingProps.children), e.flags |= 2, n.memoizedState = null, e;
  }
  function wg(e, n, t, r, o, a, i, c) {
    if (t) return n.flags & 256 ? (dr(n), n.flags &= -257, $s(e, n, c)) : n.memoizedState !== null ? (fr(), n.child = e.child, n.flags |= 128, null) : (fr(), a = o.fallback, i = n.mode, o = Rs({ mode: "visible", children: o.children }, i), a = Tr(a, i, c, null), a.flags |= 2, o.return = n, a.return = n, o.sibling = a, n.child = o, Kr(n, e.child, null, c), o = n.child, o.memoizedState = Ku(c), o.childLanes = Wu(e, r, c), n.memoizedState = Hu, Da(null, o));
    if (dr(n), Wl(a)) {
      if (r = a.nextSibling && a.nextSibling.dataset, r) var p = r.dgst;
      return r = p, r !== "" && (o = Error(u(419)), o.stack = "", o.digest = r, ga({ value: o, source: null, stack: null })), $s(e, n, c);
    }
    if (on || Rr(e, n, c, !1), r = (c & e.childLanes) !== 0, on || r) {
      if (cr.current !== null) return $s(e, n, c);
      if (r = $e, r !== null && (o = ns(r, c), o !== 0 && o !== i.retryLane)) throw i.retryLane = o, jr(e, o), On(r, e, o), qu;
      return Kl(a) || oi(), $s(e, n, c);
    }
    return Kl(a) ? (n.flags |= 192, n.child = e.child, null) : (e = i.treeContext, qe = tt(a.nextSibling), cn = n, ye = !0, rr = null, et = !1, e !== null && fd(n, e), n = Gu(n, o.children), n.flags |= 134221824, n);
  }
  function Pf(e, n, t) {
    e.lanes |= n;
    var r = e.alternate;
    r !== null && (r.lanes |= n), bs(e.return, n, t);
  }
  function zf(e) {
    for (var n = null; e !== null; ) {
      var t = e.alternate;
      t !== null && Ds(t) === null && (n = e), e = e.sibling;
    }
    return n;
  }
  function Us(e, n, t, r, o, a) {
    var i = e.memoizedState;
    i === null ? e.memoizedState = { isBackwards: n, rendering: null, renderingStartTime: 0, last: r, tail: t, tailMode: o, treeForkCount: a } : (i.isBackwards = n, i.rendering = null, i.renderingStartTime = 0, i.last = r, i.tail = t, i.tailMode = o, i.treeForkCount = a);
  }
  function Qu(e) {
    var n = e.child;
    for (e.child = null; n !== null; ) {
      var t = n.sibling;
      n.sibling = e.child, e.child = n, n = t;
    }
  }
  function Yu(e, n, t) {
    var r = n.pendingProps, o = r.revealOrder, a = r.tail;
    r = r.children;
    var i = gn.current;
    if (n.flags & 128) return Sa(n, i), null;
    var c = (i & 2) !== 0;
    if (c ? (i = i & 1 | 2, n.flags |= 128) : i &= 1, Sa(n, i), o === "backwards" && e !== null ? (Qu(e), un(e, n, r, t), Qu(e)) : un(e, n, r, t), r = ye ? ha : 0, !c && e !== null && (e.flags & 128) !== 0) e: for (e = n.child; e !== null; ) {
      if (e.tag === 13) e.memoizedState !== null && Pf(e, t, n);
      else if (e.tag === 19) Pf(e, t, n);
      else if (e.child !== null) {
        e.child.return = e, e = e.child;
        continue;
      }
      if (e === n) break e;
      for (; e.sibling === null; ) {
        if (e.return === null || e.return === n) break e;
        e = e.return;
      }
      e.sibling.return = e.return, e = e.sibling;
    }
    switch (o) {
      case "backwards":
        t = zf(n.child), t === null ? (o = n.child, n.child = null) : (o = t.sibling, t.sibling = null, Qu(n)), Us(n, !0, o, null, a, r);
        break;
      case "unstable_legacy-backwards":
        for (t = null, o = n.child, n.child = null; o !== null; ) {
          if (e = o.alternate, e !== null && Ds(e) === null) {
            n.child = o;
            break;
          }
          e = o.sibling, o.sibling = t, t = o, o = e;
        }
        Us(n, !0, t, null, a, r);
        break;
      case "together":
        Us(n, !1, null, null, void 0, r);
        break;
      case "independent":
        n.memoizedState = null;
        break;
      default:
        t = zf(n.child), t === null ? (o = n.child, n.child = null) : (o = t.sibling, t.sibling = null), Us(n, !1, o, t, a, r);
    }
    return n.child;
  }
  function Mf(e, n, t) {
    var r = n.pendingProps;
    return ar(n, n.type, r.value), un(e, n, r.children, t), n.child;
  }
  function Ut(e, n, t) {
    if (e !== null && (n.dependencies = e.dependencies), gr |= n.lanes, (t & n.childLanes) === 0) if (e !== null) {
      if (Rr(e, n, t, !1), (t & n.childLanes) === 0) return null;
    } else return null;
    if (e !== null && n.child !== e.child) throw Error(u(153));
    if (n.child !== null) {
      for (e = n.child, t = jt(e, e.pendingProps), n.child = t, t.return = n; e.sibling !== null; ) e = e.sibling, t = t.sibling = jt(e, e.pendingProps), t.return = n;
      t.sibling = null;
    }
    return n.child;
  }
  function Xu(e, n) {
    return (e.lanes & n) !== 0 ? !0 : (e = e.dependencies, !!(e !== null && ks(e)));
  }
  function Eg(e, n, t) {
    switch (n.tag) {
      case 3:
        Wt(n, n.stateNode.containerInfo), ar(n, tn, e.memoizedState.cache), Lr();
        break;
      case 27:
      case 5:
        xr(n);
        break;
      case 4:
        Wt(n, n.stateNode.containerInfo);
        break;
      case 10:
        ar(n, n.type, n.memoizedProps.value);
        break;
      case 31:
        if (n.memoizedState !== null) return n.flags |= 128, Eu(n), null;
        break;
      case 13:
        var r = n.memoizedState;
        if (r !== null) {
          if (r.dehydrated !== null) return dr(n), n.flags |= 128, null;
          r = Rr(e, n, t, !1);
          var o = n.child.childLanes;
          return r || (t & o) !== 0 ? Bf(e, n, t) : (dr(n), e = Ut(e, n, t), e !== null ? e.sibling : null);
        }
        dr(n);
        break;
      case 19:
        if (n.flags & 128) return Yu(e, n, t);
        if (o = (e.flags & 128) !== 0, r = (t & n.childLanes) !== 0, r || (Rr(e, n, t, !1), r = (t & n.childLanes) !== 0), o) {
          if (r) return Yu(e, n, t);
          n.flags |= 128;
        }
        if (o = n.memoizedState, o !== null && (o.rendering = null, o.tail = null, o.lastEffect = null), Sa(n, gn.current), r) break;
        return null;
      case 22:
        return n.lanes = 0, Cf(e, n, t, n.pendingProps);
      case 24:
        ar(n, tn, e.memoizedState.cache);
    }
    return Ut(e, n, t);
  }
  function Of(e, n, t) {
    if (e !== null) if (e.memoizedProps !== n.pendingProps) on = !0;
    else {
      if (!Xu(e, t) && (n.flags & 128) === 0) return on = !1, Eg(e, n, t);
      on = (e.flags & 131072) !== 0;
    }
    else on = !1, ye && (n.flags & 1048576) !== 0 && dd(n, ha, n.index);
    switch (n.lanes = 0, n.tag) {
      case 16:
        e: {
          var r = n.pendingProps;
          if (e = Vr(n.elementType), n.type = e, typeof e == "function") ou(e) ? (r = Gr(e, r), n.tag = 1, n = Nf(null, n, e, r, t)) : (n.tag = 0, n = Vu(null, n, e, r, t));
          else {
            if (e != null) {
              var o = e.$$typeof;
              if (o === I) {
                n.tag = 11, n = Ef(null, n, e, r, t);
                break e;
              } else if (o === ze) {
                n.tag = 14, n = _f(null, n, e, r, t);
                break e;
              } else if (o === Ke) {
                n.tag = 10, n.type = e, n = Mf(null, n, t);
                break e;
              }
            }
            throw n = ge(e) || e, Error(u(306, n, ""));
          }
        }
        return n;
      case 0:
        return Vu(e, n, n.type, n.pendingProps, t);
      case 1:
        return r = n.type, o = Gr(r, n.pendingProps), Nf(e, n, r, o, t);
      case 3:
        e: {
          if (Wt(n, n.stateNode.containerInfo), e === null) throw Error(u(387));
          r = n.pendingProps;
          var a = n.memoizedState;
          o = a.element, vu(e, n), _a(n, r, null, t);
          var i = n.memoizedState;
          if (r = i.cache, ar(n, tn, r), r !== a.cache && du(n, [tn], t, !0), Ea(), r = i.element, a.isDehydrated) if (a = { element: r, isDehydrated: !1, cache: i.cache }, n.updateQueue.baseState = a, n.memoizedState = a, n.flags & 256) {
            n = Af(e, n, r, t);
            break e;
          } else if (r !== o) {
            o = Xn(Error(u(424)), n), ga(o), n = Af(e, n, r, t);
            break e;
          } else {
            switch (e = n.stateNode.containerInfo, e.nodeType) {
              case 9:
                e = e.body;
                break;
              default:
                e = e.nodeName === "HTML" ? e.ownerDocument.body : e;
            }
            for (qe = tt(e.firstChild), cn = n, ye = !0, rr = null, et = !0, t = Sd(n, null, r, t), n.child = t; t; ) t.flags = t.flags & -3 | 134221824, t = t.sibling;
          }
          else {
            if (Lr(), r === o) {
              n = Ut(e, n, t);
              break e;
            }
            un(e, n, r, t);
          }
          n = n.child;
        }
        return n;
      case 26:
        return Oo(e, n), e === null ? (t = sm(n.type, null, n.pendingProps, null)) ? n.memoizedState = t : ye || (n.stateNode = Ip(n.type, n.pendingProps, at.current, n)) : n.memoizedState = sm(n.type, e.memoizedProps, n.pendingProps, e.memoizedState), null;
      case 27:
        return xr(n), e === null && ye && (r = n.stateNode = tm(n.type, n.pendingProps, at.current), cn = n, et = !0, o = qe, kr(n.type) ? (Gl = o, qe = tt(r.firstChild)) : qe = o), un(e, n, n.pendingProps.children, t), Oo(e, n), e === null && (n.flags |= 4194304), n.child;
      case 5:
        return e === null && ye && ((o = r = qe) && (r = gv(r, n.type, n.pendingProps, et), r !== null ? (n.stateNode = r, cn = n, qe = tt(r.firstChild), et = !1, o = !0) : o = !1), o || or(n)), xr(n), o = n.type, a = n.pendingProps, i = e !== null ? e.memoizedProps : null, r = a.children, Il(o, a) ? r = null : i !== null && Il(o, i) && (n.flags |= 32), n.memoizedState !== null && (o = Cu(e, n, dg, null, null, t), Zo._currentValue = o), Oo(e, n), un(e, n, r, t), n.child;
      case 6:
        return e === null && ye && ((e = t = qe) && (t = vv(t, n.pendingProps, et), t !== null ? (n.stateNode = t, cn = n, qe = null, e = !0) : e = !1), e || or(n)), null;
      case 13:
        return Bf(e, n, t);
      case 4:
        return Wt(n, n.stateNode.containerInfo), r = n.pendingProps, e === null ? n.child = Kr(n, null, r, t) : un(e, n, r, t), n.child;
      case 11:
        return Ef(e, n, n.type, n.pendingProps, t);
      case 7:
        return r = n.pendingProps, Oo(e, n), un(e, n, r, t), n.child;
      case 8:
        return un(e, n, n.pendingProps.children, t), n.child;
      case 12:
        return un(e, n, n.pendingProps.children, t), n.child;
      case 10:
        return Mf(e, n, t);
      case 9:
        return o = n.type._context, r = n.pendingProps.children, $r(n), o = mn(o), r = r(o), n.flags |= 1, un(e, n, r, t), n.child;
      case 14:
        return _f(e, n, n.type, n.pendingProps, t);
      case 15:
        return Sf(e, n, n.type, n.pendingProps, t);
      case 19:
        return Yu(e, n, t);
      case 31:
        return kg(e, n, t);
      case 22:
        return Cf(e, n, t, n.pendingProps);
      case 24:
        return $r(n), r = mn(tn), e === null ? (o = mu(), o === null && (o = $e, a = fu(), o.pooledCache = a, a.refCount++, a !== null && (o.pooledCacheLanes |= t), o = a), n.memoizedState = { parent: r, cache: o }, gu(n), ar(n, tn, o)) : ((e.lanes & t) !== 0 && (vu(e, n), _a(n, null, null, t), Ea()), o = e.memoizedState, a = n.memoizedState, o.parent !== r ? (o = { parent: r, cache: r }, n.memoizedState = o, n.lanes === 0 && (n.memoizedState = n.updateQueue.baseState = o), ar(n, tn, r)) : (r = a.cache, ar(n, tn, r), r !== o.cache && du(n, [tn], t, !0))), un(e, n, n.pendingProps.children, t), n.child;
      case 30:
        return n.stateNode === null && (n.stateNode = { autoName: null, paired: null, clones: null, ref: null }), r = n.pendingProps, r.name != null && r.name !== "auto" ? n.flags |= e === null ? 18882560 : 18874368 : ye && vs(n), e !== null && e.memoizedProps.name !== r.name ? n.flags |= 4194816 : Oo(e, n), un(e, n, r.children, t), n.child;
      case 29:
        throw n.pendingProps;
    }
    throw Error(u(156, n.tag));
  }
  function qt(e) {
    e.flags |= 4;
  }
  function Ju(e, n, t, r, o) {
    var a;
    if ((a = (e.mode & 32) !== 0) && (a = t === null ? cm(n, r) : cm(n, r) && (r.src !== t.src || r.srcSet !== t.srcSet)), a) {
      if (e.flags |= 16777216, (o & 335544128) === o) if (e.stateNode.complete) e.flags |= 8192;
      else if (gp()) e.flags |= 8192;
      else throw Hr = Ss, hu;
    } else e.flags &= -16777217;
  }
  function jf(e, n) {
    if (n.type !== "stylesheet" || (n.state.loading & 4) !== 0) e.flags &= -16777217;
    else if (e.flags |= 16777216, !dm(n)) if (gp()) e.flags |= 8192;
    else throw Hr = Ss, hu;
  }
  function qs(e, n) {
    n !== null && (e.flags |= 4), e.flags & 16384 && (n = e.tag !== 22 ? po() : 536870912, e.lanes |= n, Ro |= n);
  }
  function Na(e, n) {
    if (!ye) switch (e.tailMode) {
      case "visible":
        break;
      case "collapsed":
        for (var t = e.tail, r = null; t !== null; ) t.alternate !== null && (r = t), t = t.sibling;
        r === null ? n || e.tail === null ? e.tail = null : e.tail.sibling = null : r.sibling = null;
        break;
      default:
        for (n = e.tail, t = null; n !== null; ) n.alternate !== null && (t = n), n = n.sibling;
        t === null ? e.tail = null : t.sibling = null;
    }
  }
  function Ve(e) {
    var n = e.alternate !== null && e.alternate.child === e.child, t = 0, r = 0;
    if (n) for (var o = e.child; o !== null; ) t |= o.lanes | o.childLanes, r |= o.subtreeFlags & 1206910976, r |= o.flags & 1206910976, o.return = e, o = o.sibling;
    else for (o = e.child; o !== null; ) t |= o.lanes | o.childLanes, r |= o.subtreeFlags, r |= o.flags, o.return = e, o = o.sibling;
    return e.subtreeFlags |= r, e.childLanes = t, n;
  }
  function _g(e, n, t) {
    var r = n.pendingProps;
    switch (iu(n), n.tag) {
      case 16:
      case 15:
      case 0:
      case 11:
      case 7:
      case 8:
      case 12:
      case 9:
      case 14:
        return Ve(n), null;
      case 1:
        return Ve(n), null;
      case 3:
        return t = n.stateNode, r = null, e !== null && (r = e.memoizedState.cache), n.memoizedState.cache !== r && (n.flags |= 2048), It(tn), Gt(), t.pendingContext && (t.context = t.pendingContext, t.pendingContext = null), (e === null || e.child === null) && (Do(n) ? qt(n) : e === null || e.memoizedState.isDehydrated && (n.flags & 256) === 0 || (n.flags |= 1024, lu())), Ve(n), null;
      case 26:
        var o = n.type, a = n.memoizedState;
        return e === null ? (qt(n), a !== null ? (Ve(n), jf(n, a)) : (Ve(n), Ju(n, o, null, r, t))) : a ? a !== e.memoizedState ? (qt(n), Ve(n), jf(n, a)) : (Ve(n), n.flags &= -16777217) : (e = e.memoizedProps, e !== r && qt(n), Ve(n), Ju(n, o, e, r, t)), null;
      case 27:
        if (oo(n), t = at.current, o = n.type, e !== null && n.stateNode != null) e.memoizedProps !== r && qt(n);
        else {
          if (!r) {
            if (n.stateNode === null) throw Error(u(166));
            return Ve(n), n.subtreeFlags &= -33554433, null;
          }
          e = En.current, Do(n) ? pd(n) : (e = tm(o, r, t), n.stateNode = e, qt(n));
        }
        return Ve(n), n.subtreeFlags &= -33554433, null;
      case 5:
        if (oo(n), o = n.type, e !== null && n.stateNode != null) e.memoizedProps !== r && qt(n);
        else {
          if (!r) {
            if (n.stateNode === null) throw Error(u(166));
            return Ve(n), n.subtreeFlags &= -33554433, null;
          }
          if (a = En.current, Do(n)) pd(n);
          else {
            var i = Ra(at.current);
            switch (a) {
              case 1:
                a = i.createElementNS("http://www.w3.org/2000/svg", o);
                break;
              case 2:
                a = i.createElementNS("http://www.w3.org/1998/Math/MathML", o);
                break;
              default:
                switch (o) {
                  case "svg":
                    a = i.createElementNS("http://www.w3.org/2000/svg", o);
                    break;
                  case "math":
                    a = i.createElementNS("http://www.w3.org/1998/Math/MathML", o);
                    break;
                  case "script":
                    a = i.createElement("div"), a.innerHTML = "<script><\/script>", a = a.removeChild(a.firstChild);
                    break;
                  case "select":
                    a = typeof r.is == "string" ? i.createElement("select", { is: r.is }) : i.createElement("select"), r.multiple ? a.multiple = !0 : r.size && (a.size = r.size);
                    break;
                  default:
                    a = typeof r.is == "string" ? i.createElement(o, { is: r.is }) : i.createElement(o);
                }
            }
            a[nn] = n, a[pn] = r;
            e: for (i = n.child; i !== null; ) {
              if (i.tag === 5 || i.tag === 6) a.appendChild(i.stateNode);
              else if (i.tag !== 4 && i.tag !== 27 && i.child !== null) {
                i.child.return = i, i = i.child;
                continue;
              }
              if (i === n) break e;
              for (; i.sibling === null; ) {
                if (i.return === null || i.return === n) break e;
                i = i.return;
              }
              i.sibling.return = i.return, i = i.sibling;
            }
            n.stateNode = a;
            e: switch (yn(a, o, r), o) {
              case "button":
              case "input":
              case "select":
              case "textarea":
                r = !!r.autoFocus;
                break e;
              case "img":
                r = !0;
                break e;
              default:
                r = !1;
            }
            r && qt(n);
          }
        }
        return Ve(n), n.subtreeFlags &= -33554433, Ju(n, n.type, e === null ? null : e.memoizedProps, n.pendingProps, t), null;
      case 6:
        if (e && n.stateNode != null) e.memoizedProps !== r && qt(n);
        else {
          if (typeof r != "string" && n.stateNode === null) throw Error(u(166));
          if (e = at.current, Do(n)) {
            if (e = n.stateNode, t = n.memoizedProps, r = null, o = cn, o !== null) switch (o.tag) {
              case 27:
              case 5:
                r = o.memoizedProps;
            }
            e[nn] = n, e = !!(e.nodeValue === t || r !== null && r.suppressHydrationWarning === !0 || Op(e.nodeValue, t)), e || or(n, !0);
          } else e = Ra(e).createTextNode(r), e[nn] = n, n.stateNode = e;
        }
        return Ve(n), null;
      case 31:
        if (t = n.memoizedState, e === null || e.memoizedState !== null) {
          if (r = Do(n), t !== null) {
            if (e === null) {
              if (!r) throw Error(u(318));
              if (e = n.memoizedState, e = e !== null ? e.dehydrated : null, !e) throw Error(u(557));
              e[nn] = n;
            } else Lr(), (n.flags & 128) === 0 && (n.memoizedState = null), n.flags |= 4;
            Ve(n), e = !1;
          } else t = lu(), e !== null && e.memoizedState !== null && (e.memoizedState.hydrationErrors = t), e = !0;
          if (!e) return n.flags & 256 ? (Rn(n), n) : (Rn(n), null);
          if ((n.flags & 128) !== 0) throw Error(u(558));
        }
        return Ve(n), null;
      case 13:
        if (r = n.memoizedState, e === null || e.memoizedState !== null && e.memoizedState.dehydrated !== null) {
          if (o = Do(n), r !== null && r.dehydrated !== null) {
            if (e === null) {
              if (!o) throw Error(u(318));
              if (o = n.memoizedState, o = o !== null ? o.dehydrated : null, !o) throw Error(u(317));
              o[nn] = n;
            } else Lr(), (n.flags & 128) === 0 && (n.memoizedState = null), n.flags |= 4;
            Ve(n), o = !1;
          } else o = lu(), e !== null && e.memoizedState !== null && (e.memoizedState.hydrationErrors = o), o = !0;
          if (!o) return n.flags & 256 ? (Rn(n), n) : (Rn(n), null);
        }
        return Rn(n), (n.flags & 128) !== 0 ? (n.lanes = t, n) : (t = r !== null, e = e !== null && e.memoizedState !== null, t && (r = n.child, o = null, r.alternate !== null && r.alternate.memoizedState !== null && r.alternate.memoizedState.cachePool !== null && (o = r.alternate.memoizedState.cachePool.pool), a = null, r.memoizedState !== null && r.memoizedState.cachePool !== null && (a = r.memoizedState.cachePool.pool), a !== o && (r.flags |= 2048)), t !== e && t && (n.child.flags |= 8192), qs(n, n.updateQueue), Ve(n), null);
      case 4:
        return Gt(), e === null && Ml(n.stateNode.containerInfo), n.flags |= 67108864, Ve(n), null;
      case 10:
        return It(n.type), Ve(n), null;
      case 19:
        if (_u(n), r = n.memoizedState, r === null) return Ve(n), null;
        if (o = (n.flags & 128) !== 0, a = r.rendering, a === null) if (o) Na(r, !1);
        else {
          if (Je !== 0 || e !== null && (e.flags & 128) !== 0) for (e = n.child; e !== null; ) {
            if (a = Ds(e), a !== null) {
              for (n.flags |= 128, Na(r, !1), e = a.updateQueue, n.updateQueue = e, qs(n, e), n.subtreeFlags = 0, e = t, t = n.child; t !== null; ) ud(t, e), t = t.sibling;
              return Sa(n, gn.current & 1 | 2), ye && Tt(n, r.treeForkCount), n.child;
            }
            e = e.sibling;
          }
          r.tail !== null && wn() > ei && (n.flags |= 128, o = !0, Na(r, !1), n.lanes = 4194304);
        }
        else {
          if (!o) if (e = Ds(a), e !== null) {
            if (n.flags |= 128, o = !0, e = e.updateQueue, n.updateQueue = e, qs(n, e), Na(r, !0), r.tail === null && r.tailMode !== "collapsed" && r.tailMode !== "visible" && !a.alternate && !ye) return Ve(n), null;
          } else 2 * wn() - r.renderingStartTime > ei && t !== 536870912 && (n.flags |= 128, o = !0, Na(r, !1), n.lanes = 4194304);
          r.isBackwards ? (a.sibling = n.child, n.child = a) : (e = r.last, e !== null ? e.sibling = a : n.child = a, r.last = a);
        }
        if (r.tail !== null) {
          e = r.tail;
          e: {
            for (t = e; t !== null; ) {
              if (t.alternate !== null) {
                t = !1;
                break e;
              }
              t = t.sibling;
            }
            t = !0;
          }
          return r.rendering = e, r.tail = e.sibling, r.renderingStartTime = wn(), e.sibling = null, a = gn.current, a = o ? a & 1 | 2 : a & 1, r.tailMode === "visible" || r.tailMode === "collapsed" || !t || ye ? Sa(n, a) : (t = a, Ie(hn, n), Ie(gn, t), xn === null && (xn = n)), ye && Tt(n, r.treeForkCount), e;
        }
        return Ve(n), null;
      case 22:
      case 23:
        return Rn(n), wu(), r = n.memoizedState !== null, e !== null ? e.memoizedState !== null !== r && (n.flags |= 8192) : r && (n.flags |= 8192), r ? (t & 536870912) !== 0 && (n.flags & 128) === 0 && (Ve(n), n.subtreeFlags & 6 && (n.flags |= 8192)) : Ve(n), t = n.updateQueue, t !== null && qs(n, t.retryQueue), t = null, e !== null && e.memoizedState !== null && e.memoizedState.cachePool !== null && (t = e.memoizedState.cachePool.pool), r = null, n.memoizedState !== null && n.memoizedState.cachePool !== null && (r = n.memoizedState.cachePool.pool), r !== t && (n.flags |= 2048), e !== null && Ye(qr), null;
      case 24:
        return t = null, e !== null && (t = e.memoizedState.cache), n.memoizedState.cache !== t && (n.flags |= 2048), It(tn), Ve(n), null;
      case 25:
        return null;
      case 30:
        return n.flags |= 33554432, Ve(n), null;
    }
    throw Error(u(156, n.tag));
  }
  function Sg(e, n) {
    switch (iu(n), n.tag) {
      case 1:
        return e = n.flags, e & 65536 ? (n.flags = e & -65537 | 128, n) : null;
      case 3:
        return It(tn), Gt(), e = n.flags, (e & 65536) !== 0 && (e & 128) === 0 ? (n.flags = e & -65537 | 128, n) : null;
      case 26:
      case 27:
      case 5:
        return oo(n), null;
      case 31:
        if (n.memoizedState !== null) {
          if (Rn(n), n.alternate === null) throw Error(u(340));
          Lr();
        }
        return e = n.flags, e & 65536 ? (n.flags = e & -65537 | 128, n) : null;
      case 13:
        if (Rn(n), e = n.memoizedState, e !== null && e.dehydrated !== null) {
          if (n.alternate === null) throw Error(u(340));
          Lr();
        }
        return e = n.flags, e & 65536 ? (n.flags = e & -65537 | 128, n) : null;
      case 19:
        return _u(n), e = n.flags, e & 65536 ? (n.flags = e & -65537 | 128, e = n.memoizedState, e !== null && (e.rendering = null, e.tail = null), n.flags |= 4, n) : null;
      case 4:
        return Gt(), null;
      case 10:
        return It(n.type), null;
      case 22:
      case 23:
        return Rn(n), wu(), e !== null && Ye(qr), e = n.flags, e & 65536 ? (n.flags = e & -65537 | 128, n) : null;
      case 24:
        return It(tn), null;
      case 25:
        return null;
      default:
        return null;
    }
  }
  function Tf(e, n) {
    switch (iu(n), n.tag) {
      case 3:
        It(tn), Gt();
        break;
      case 26:
      case 27:
      case 5:
        oo(n);
        break;
      case 4:
        Gt();
        break;
      case 31:
        n.memoizedState !== null && Rn(n);
        break;
      case 13:
        Rn(n);
        break;
      case 19:
        _u(n);
        break;
      case 10:
        It(n.type);
        break;
      case 22:
      case 23:
        Rn(n), wu(), e !== null && Ye(qr);
        break;
      case 24:
        It(tn);
    }
  }
  function Aa(e, n) {
    try {
      var t = n.updateQueue, r = t !== null ? t.lastEffect : null;
      if (r !== null) {
        var o = r.next;
        t = o;
        do {
          if ((t.tag & e) === e) {
            r = void 0;
            var a = t.create, i = t.inst;
            r = a(), i.destroy = r;
          }
          t = t.next;
        } while (t !== o);
      }
    } catch (c) {
      je(n, n.return, c);
    }
  }
  function pr(e, n, t) {
    try {
      var r = n.updateQueue, o = r !== null ? r.lastEffect : null;
      if (o !== null) {
        var a = o.next;
        r = a;
        do {
          if ((r.tag & e) === e) {
            var i = r.inst, c = i.destroy;
            if (c !== void 0) {
              i.destroy = void 0, o = n;
              var p = t, k = c;
              try {
                k();
              } catch (x) {
                je(o, p, x);
              }
            }
          }
          r = r.next;
        } while (r !== a);
      }
    } catch (x) {
      je(n, n.return, x);
    }
  }
  function Lf(e) {
    var n = e.updateQueue;
    if (n !== null) {
      var t = e.stateNode;
      try {
        xd(n, t);
      } catch (r) {
        je(e, e.return, r);
      }
    }
  }
  function If(e, n, t) {
    t.props = Gr(e.type, e.memoizedProps), t.state = e.memoizedState;
    try {
      t.componentWillUnmount();
    } catch (r) {
      je(e, n, r);
    }
  }
  function kt(e, n) {
    try {
      var t = e.ref;
      if (t !== null) {
        switch (e.tag) {
          case 26:
          case 27:
          case 5:
            var r = e.stateNode;
            break;
          case 30:
            var o = e.stateNode, a = Mt(e.memoizedProps, o);
            (o.ref === null || o.ref.name !== a) && (o.ref = Kp(a)), r = o.ref;
            break;
          case 7:
            if (e.stateNode === null) {
              var i = new Hn(e);
              y(e.child, !1, mv, i, void 0, void 0), e.stateNode = i;
            }
            r = e.stateNode;
            break;
          default:
            r = e.stateNode;
        }
        typeof t == "function" ? e.refCleanup = t(r) : t.current = r;
      }
    } catch (c) {
      je(e, n, c);
    }
  }
  function vn(e, n) {
    var t = e.ref, r = e.refCleanup;
    if (t !== null) if (typeof r == "function") try {
      r();
    } catch (o) {
      je(e, n, o);
    } finally {
      e.refCleanup = null, e = e.alternate, e != null && (e.refCleanup = null);
    }
    else if (typeof t == "function") try {
      t(null);
    } catch (o) {
      je(e, n, o);
    }
    else t.current = null;
  }
  function Vs(e, n) {
    if ((e.tag === 5 || e.tag === 27 || e.tag === 6) && e.alternate === null && n !== null) for (var t = 0; t < n.length; t++) Jp(e.stateNode, n[t]);
  }
  function Rf(e) {
    for (var n = e.return; n !== null && (el(n) && Jp(e.stateNode, n.stateNode), !Zu(n)); ) n = n.return;
  }
  function Ba(e) {
    for (var n = e.return; n !== null && (el(n) && hv(e.stateNode, n.stateNode), !Zu(n)); ) n = n.return;
  }
  function Zu(e) {
    return e.tag === 5 || e.tag === 3 || e.tag === 27;
  }
  function el(e) {
    return e && e.tag === 7 && e.stateNode !== null;
  }
  function nl(e) {
    var n = e.type, t = e.memoizedProps, r = e.stateNode;
    try {
      e: switch (n) {
        case "button":
        case "input":
        case "select":
        case "textarea":
          t.autoFocus && r.focus();
          break e;
        case "img":
          t.src ? r.src = t.src : t.srcSet && (r.srcset = t.srcSet);
      }
    } catch (o) {
      je(e, e.return, o);
    }
  }
  function tl(e, n, t) {
    try {
      var r = e.stateNode;
      Yg(r, e.type, t, n), r[pn] = n;
    } catch (o) {
      je(e, e.return, o);
    }
  }
  function $f(e) {
    return e.tag === 5 || e.tag === 3 || e.tag === 26 || e.tag === 27 && kr(e.type) || e.tag === 4;
  }
  function rl(e) {
    e: for (; ; ) {
      for (; e.sibling === null; ) {
        if (e.return === null || $f(e.return)) return null;
        e = e.return;
      }
      for (e.sibling.return = e.return, e = e.sibling; e.tag !== 5 && e.tag !== 6 && e.tag !== 18; ) {
        if (e.tag === 27 && kr(e.type) || e.flags & 2 || e.child === null || e.tag === 4) continue e;
        e.child.return = e, e = e.child;
      }
      if (!(e.flags & 2)) return e.stateNode;
    }
  }
  function ol(e, n, t, r) {
    var o = e.tag;
    if (o === 5 || o === 6) o = e.stateNode, n ? (t.nodeType === 9 ? t.body : t.nodeName === "HTML" ? t.ownerDocument.body : t).insertBefore(o, n) : (n = t.nodeType === 9 ? t.body : t.nodeName === "HTML" ? t.ownerDocument.body : t, n.appendChild(o), t = t._reactRootContainer, t != null || n.onclick !== null || (n.onclick = vt)), Vs(e, r), Ae = !0;
    else if (o !== 4 && (o === 27 && (Vs(e, r), r = null, kr(e.type) && (t = e.stateNode, n = null)), e = e.child, e !== null)) for (ol(e, n, t, r), e = e.sibling; e !== null; ) ol(e, n, t, r), e = e.sibling;
  }
  function Hs(e, n, t, r) {
    var o = e.tag;
    if (o === 5 || o === 6) o = e.stateNode, n ? t.insertBefore(o, n) : t.appendChild(o), Vs(e, r), Ae = !0;
    else if (o !== 4 && (o === 27 && (Vs(e, r), r = null, kr(e.type) && (t = e.stateNode)), e = e.child, e !== null)) for (Hs(e, n, t, r), e = e.sibling; e !== null; ) Hs(e, n, t, r), e = e.sibling;
  }
  function Uf(e) {
    var n = e.stateNode, t = e.memoizedProps;
    try {
      for (var r = e.type, o = n.attributes; o.length; ) n.removeAttributeNode(o[0]);
      yn(n, r, t), n[nn] = e, n[pn] = t;
    } catch (a) {
      je(e, e.return, a);
    }
  }
  var Ks = !1, $n = null;
  function qf(e) {
    (e.tag === 30 || (e.subtreeFlags & 33554432) !== 0) && (Ks = !0);
  }
  var wt = null;
  function Vf() {
    var e = wt;
    return wt = null, e;
  }
  var Pn = 0;
  function jo(e, n, t, r, o) {
    return Pn = 0, Hf(e.child, n, t, r, o);
  }
  function Hf(e, n, t, r, o) {
    for (var a = !1; e !== null; ) {
      if (e.tag === 5) {
        var i = e.stateNode;
        if (r !== null) {
          var c = Ul(i);
          r.push(c), c.view && (a = !0);
        } else a || Ul(i).view && (a = !0);
        Ks = !0, Vp(i, Pn === 0 ? n : n + "_" + Pn, t), Pn++;
      } else (e.tag !== 22 || e.memoizedState === null) && (e.tag === 30 && o || Hf(e.child, n, t, r, o) && (a = !0));
      e = e.sibling;
    }
    return a;
  }
  function Et(e, n) {
    for (; e !== null; ) e.tag === 5 ? Hp(e.stateNode, e.memoizedProps) : (e.tag !== 22 || e.memoizedState === null) && (e.tag === 30 && n || Et(e.child, n)), e = e.sibling;
  }
  function Ws(e) {
    if ((e.subtreeFlags & 18874368) !== 0) for (e = e.child; e !== null; ) {
      if ((e.tag !== 22 || e.memoizedState === null) && (Ws(e), e.tag === 30 && (e.flags & 18874368) !== 0 && e.stateNode.paired)) {
        var n = e.memoizedProps;
        if (n.name == null || n.name === "auto") throw Error(u(544));
        var t = n.name;
        n = Ot(n.default, n.share), n !== "none" && (jo(e, t, n, null, !1) || Et(e.child, !1));
      }
      e = e.sibling;
    }
  }
  function al(e, n) {
    if (e.tag === 30) {
      var t = e.stateNode, r = e.memoizedProps, o = Mt(r, t), a = Ot(r.default, t.paired ? r.share : r.enter);
      a !== "none" ? jo(e, o, a, null, !1) ? (Ws(e), t.paired || n || Vo(e, r.onEnter)) : Et(e.child, !1) : Ws(e);
    } else if ((e.subtreeFlags & 33554432) !== 0) for (e = e.child; e !== null; ) al(e, n), e = e.sibling;
    else Ws(e);
  }
  function sl(e) {
    if ($n !== null && $n.size !== 0) {
      var n = $n;
      if ((e.subtreeFlags & 18874368) !== 0) for (e = e.child; e !== null; ) {
        if (e.tag !== 22 || e.memoizedState === null) {
          if (e.tag === 30 && (e.flags & 18874368) !== 0) {
            var t = e.memoizedProps, r = t.name;
            if (r != null && r !== "auto") {
              var o = n.get(r);
              if (o !== void 0) {
                var a = Ot(t.default, t.share);
                if (a !== "none" && (jo(e, r, a, null, !1) ? (a = e.stateNode, o.paired = a, a.paired = o, Vo(e, t.onShare)) : Et(e.child, !1)), n.delete(r), n.size === 0) break;
              }
            }
          }
          sl(e);
        }
        e = e.sibling;
      }
    }
  }
  function il(e) {
    if (e.tag === 30) {
      var n = e.memoizedProps, t = Mt(n, e.stateNode), r = $n !== null ? $n.get(t) : void 0, o = Ot(n.default, r !== void 0 ? n.share : n.exit);
      o !== "none" && (jo(e, t, o, null, !1) ? r !== void 0 ? (o = e.stateNode, r.paired = o, o.paired = r, $n.delete(t), Vo(e, n.onShare)) : Vo(e, n.onExit) : Et(e.child, !1)), $n !== null && sl(e);
    } else if ((e.subtreeFlags & 33554432) !== 0) for (e = e.child; e !== null; ) il(e), e = e.sibling;
    else $n !== null && sl(e);
  }
  function Kf(e) {
    for (e = e.child; e !== null; ) {
      if (e.tag === 30) {
        var n = e.memoizedProps, t = Mt(n, e.stateNode);
        n = Ot(n.default, n.update), e.flags &= -5, n !== "none" && jo(e, t, n, e.memoizedState = [], !1);
      } else (e.subtreeFlags & 33554432) !== 0 && Kf(e);
      e = e.sibling;
    }
  }
  function ul(e) {
    if ((e.subtreeFlags & 18874368) !== 0) for (e = e.child; e !== null; ) {
      if (e.tag !== 22 || e.memoizedState === null) {
        if (e.tag === 30 && (e.flags & 18874368) !== 0) {
          var n = e.stateNode;
          n.paired !== null && (n.paired = null, Et(e.child, !1));
        }
        ul(e);
      }
      e = e.sibling;
    }
  }
  function Gs(e) {
    if (e.tag === 30) e.stateNode.paired = null, Et(e.child, !1), ul(e);
    else if ((e.subtreeFlags & 33554432) !== 0) for (e = e.child; e !== null; ) Gs(e), e = e.sibling;
    else ul(e);
  }
  function Wf(e) {
    for (e = e.child; e !== null; ) e.tag === 30 ? Et(e.child, !1) : (e.subtreeFlags & 33554432) !== 0 && Wf(e), e = e.sibling;
  }
  function ll(e, n, t, r, o, a, i) {
    for (var c = !1; n !== null; ) {
      if (n.tag === 5) {
        var p = n.stateNode;
        if (a !== null && Pn < a.length) {
          var k = a[Pn], x = Ul(p);
          (k.view || x.view) && (c = !0);
          var A;
          if (A = (e.flags & 4) === 0) if (x.clip) A = !0;
          else {
            A = k.rect;
            var v = x.rect;
            A = A.y !== v.y || A.x !== v.x || A.height !== v.height || A.width !== v.width;
          }
          A && (e.flags |= 4), x.abs ? x = !k.abs : (k = k.rect, x = x.rect, x = k.height !== x.height || k.width !== x.width), x && (e.flags |= 32);
        } else e.flags |= 32;
        (e.flags & 4) !== 0 && Vp(p, Pn === 0 ? t : t + "_" + Pn, o), c && (e.flags & 4) !== 0 || (wt === null && (wt = []), wt.push(p, Pn === 0 ? r : r + "_" + Pn, n.memoizedProps)), Pn++;
      } else (n.tag !== 22 || n.memoizedState === null) && (n.tag === 30 && i ? e.flags |= n.flags & 32 : ll(e, n.child, t, r, o, a, i) && (c = !0));
      n = n.sibling;
    }
    return c;
  }
  function Gf(e, n) {
    for (e = e.child; e !== null; ) {
      if (e.tag === 30) {
        var t = e.memoizedProps, r = e.stateNode, o = Mt(t, r), a = Ot(t.default, t.update), i;
        i = e.memoizedState, e.memoizedState = null, r = e;
        var c = e.child;
        Pn = 0, o = ll(r, c, o, o, a, i, !1), (e.flags & 4) !== 0 && o && Vo(e, t.onUpdate);
      } else (e.subtreeFlags & 33554432) !== 0 && Gf(e);
      e = e.sibling;
    }
  }
  var dn = !1, Pe = !1, _t = !1, cl = !1, Qf = typeof WeakSet == "function" ? WeakSet : Set, fn = null, St = !1, Pa = !1, Qs = !1, dl = !1;
  function Cg(e, n, t) {
    if (e = e.containerInfo, Tl = ea, e = Jc(e), Xi(e)) {
      if ("selectionStart" in e) var r = { start: e.selectionStart, end: e.selectionEnd };
      else e: {
        r = (r = e.ownerDocument) && r.defaultView || window;
        var o = r.getSelection && r.getSelection();
        if (o && o.rangeCount !== 0) {
          r = o.anchorNode;
          var a = o.anchorOffset, i = o.focusNode;
          o = o.focusOffset;
          try {
            r.nodeType, i.nodeType;
          } catch {
            r = null;
            break e;
          }
          var c = 0, p = -1, k = -1, x = 0, A = 0, v = e, S = null;
          n: for (; ; ) {
            for (var L; v !== r || a !== 0 && v.nodeType !== 3 || (p = c + a), v !== i || o !== 0 && v.nodeType !== 3 || (k = c + o), v.nodeType === 3 && (c += v.nodeValue.length), (L = v.firstChild) !== null; ) S = v, v = L;
            for (; ; ) {
              if (v === e) break n;
              if (S === r && ++x === a && (p = c), S === i && ++A === o && (k = c), (L = v.nextSibling) !== null) break;
              v = S, S = v.parentNode;
            }
            v = L;
          }
          r = p === -1 || k === -1 ? null : { start: p, end: k };
        } else r = null;
      }
      r = r || { start: 0, end: 0 };
    } else r = null;
    for (Ll = { focusedElem: e, selectionRange: r }, ea = !1, t = (t & 335544064) === t, fn = n, n = t ? 9270 : 1024; fn !== null; ) {
      if (e = fn, t && (r = e.deletions, r !== null)) for (a = 0; a < r.length; a++) t && il(r[a]);
      if (e.alternate === null && (e.flags & 2) !== 0) t && qf(e), Ys(t);
      else {
        if (e.tag === 22) {
          if (r = e.alternate, e.memoizedState !== null) {
            r !== null && r.memoizedState === null && t && il(r), Ys(t);
            continue;
          } else if (r !== null && r.memoizedState !== null) {
            t && qf(e), Ys(t);
            continue;
          }
        }
        r = e.child, (e.subtreeFlags & n) !== 0 && r !== null ? (r.return = e, fn = r) : (t && Kf(e), Ys(t));
      }
    }
    $n = null;
  }
  function Ys(e) {
    for (; fn !== null; ) {
      var n = fn, t = e, r = n.alternate, o = n.flags;
      switch (n.tag) {
        case 0:
        case 11:
        case 15:
          break;
        case 1:
          if ((o & 1024) !== 0 && r !== null) {
            t = void 0, o = r.memoizedProps, r = r.memoizedState;
            var a = n.stateNode;
            try {
              var i = Gr(n.type, o);
              t = a.getSnapshotBeforeUpdate(i, r), a.__reactInternalSnapshotBeforeUpdate = t;
            } catch (c) {
              je(n, n.return, c);
            }
          }
          break;
        case 3:
          if ((o & 1024) !== 0) {
            if (r = n.stateNode.containerInfo, t = r.nodeType, t === 9) Hl(r);
            else if (t === 1) switch (r.nodeName) {
              case "HEAD":
              case "HTML":
              case "BODY":
                Hl(r);
                break;
              default:
                r.textContent = "";
            }
          }
          break;
        case 5:
        case 26:
        case 27:
        case 6:
        case 4:
        case 17:
          break;
        case 30:
          t && r !== null && (t = Mt(r.memoizedProps, r.stateNode), o = n.memoizedProps, o = Ot(o.default, o.update), o !== "none" && jo(r, t, o, r.memoizedState = [], !0));
          break;
        default:
          if ((o & 1024) !== 0) throw Error(u(163));
      }
      if (r = n.sibling, r !== null) {
        r.return = n.return, fn = r;
        break;
      }
      fn = n.return;
    }
  }
  function Yf(e, n, t) {
    var r = t.flags;
    switch (t.tag) {
      case 0:
      case 11:
      case 15:
        Ct(e, t), r & 4 && Aa(5, t);
        break;
      case 1:
        if (Ct(e, t), r & 4) if (e = t.stateNode, n === null) try {
          e.componentDidMount();
        } catch (i) {
          je(t, t.return, i);
        }
        else {
          var o = Gr(t.type, n.memoizedProps);
          n = n.memoizedState;
          try {
            e.componentDidUpdate(o, n, e.__reactInternalSnapshotBeforeUpdate);
          } catch (i) {
            je(t, t.return, i);
          }
        }
        r & 64 && Lf(t), r & 512 && kt(t, t.return);
        break;
      case 3:
        if (Ct(e, t), r & 64 && (e = t.updateQueue, e !== null)) {
          if (n = null, t.child !== null) switch (t.child.tag) {
            case 27:
            case 5:
              n = t.child.stateNode;
              break;
            case 1:
              n = t.child.stateNode;
          }
          try {
            xd(e, n);
          } catch (i) {
            je(t, t.return, i);
          }
        }
        break;
      case 27:
        n === null && r & 4 && Uf(t);
      case 26:
      case 5:
        Ct(e, t), n === null && r & 4 && nl(t), r & 512 && kt(t, t.return);
        break;
      case 12:
        Ct(e, t);
        break;
      case 31:
        Ct(e, t), r & 4 && ep(e, t);
        break;
      case 13:
        Ct(e, t), r & 4 && np(e, t), r & 64 && (e = t.memoizedState, e !== null && (e = e.dehydrated, e !== null && (t = Tg.bind(null, t), yv(e, t))));
        break;
      case 22:
        if (r = t.memoizedState !== null || dn, !r) {
          var a = n !== null && n.memoizedState !== null || Pe;
          n = dn, o = Pe, dn = r, (Pe = a) && !o ? (r = 2, (t.subtreeFlags & 8772) !== 0 && (r |= 1), dt(e, t, r)) : Ct(e, t), dn = n, Pe = o;
        }
        break;
      case 30:
        Ct(e, t), r & 512 && kt(t, t.return);
        break;
      case 7:
        r & 512 && kt(t, t.return);
      default:
        Ct(e, t);
    }
  }
  function fl(e, n) {
    for (e = e.child; e !== null; ) Xf(e, n), e = e.sibling;
  }
  function Xf(e, n) {
    switch (e.tag) {
      case 5:
      case 26:
        try {
          var t = e.stateNode;
          if (n) {
            var r = t.style;
            typeof r.setProperty == "function" ? r.setProperty("display", "none", "important") : r.display = "none";
          } else {
            var o = e.stateNode, a = e.memoizedProps.style, i = a != null && a.hasOwnProperty("display") ? a.display : null;
            o.style.display = i == null || typeof i == "boolean" ? "" : ("" + i).trim();
          }
        } catch (p) {
          je(e, e.return, p);
        }
        pl(e, n);
        break;
      case 6:
        try {
          e.stateNode.nodeValue = n ? "" : e.memoizedProps, Ae = !0;
        } catch (p) {
          je(e, e.return, p);
        }
        break;
      case 18:
        try {
          var c = e.stateNode;
          n ? qp(c, !0) : qp(e.stateNode, !1);
        } catch (p) {
          je(e, e.return, p);
        }
        break;
      case 22:
      case 23:
        e.memoizedState === null && fl(e, n);
        break;
      default:
        fl(e, n);
    }
  }
  function pl(e, n) {
    if (e.subtreeFlags & 67108864) for (e = e.child; e !== null; ) {
      e: {
        var t = e, r = n;
        switch (t.tag) {
          case 4:
            Xf(t, r);
            break e;
          case 22:
            t.memoizedState === null && pl(t, r);
            break e;
          default:
            pl(t, r);
        }
      }
      e = e.sibling;
    }
  }
  function Jf(e) {
    var n = e.alternate;
    n !== null && (e.alternate = null, Jf(n)), e.child = null, e.deletions = null, e.sibling = null, e.tag === 5 && (n = e.stateNode, n !== null && He(n)), e.stateNode = null, e.return = null, e.dependencies = null, e.memoizedProps = null, e.memoizedState = null, e.pendingProps = null, e.stateNode = null, e.updateQueue = null;
  }
  var We = null, zn = !1;
  function lt(e, n, t) {
    for (t = t.child; t !== null; ) Zf(e, n, t), t = t.sibling;
  }
  function Zf(e, n, t) {
    if (_n && typeof _n.onCommitFiberUnmount == "function") try {
      _n.onCommitFiberUnmount(Nr, t);
    } catch {
    }
    switch (t.tag) {
      case 26:
        Pe || vn(t, n), lt(e, n, t), t.memoizedState ? t.memoizedState.count-- : t.stateNode && !Pe && (t = t.stateNode, t.parentNode.removeChild(t));
        break;
      case 27:
        Pe || vn(t, n), Ba(t);
        var r = We, o = zn;
        kr(t.type) && (We = t.stateNode, zn = !1), lt(e, n, t), rm(t.stateNode, t.type, t.memoizedProps), We = r, zn = o;
        break;
      case 5:
        Pe || vn(t, n), Ba(t);
      case 6:
        if (t.tag === 6 && Ba(t), r = We, o = zn, We = null, lt(e, n, t), We = r, zn = o, We !== null) if (zn) try {
          (We.nodeType === 9 ? We.body : We.nodeName === "HTML" ? We.ownerDocument.body : We).removeChild(t.stateNode), Ae = !0;
        } catch (a) {
          je(t, n, a);
        }
        else try {
          We.removeChild(t.stateNode), Ae = !0;
        } catch (a) {
          je(t, n, a);
        }
        break;
      case 18:
        We !== null && (zn ? (e = We, Up(e.nodeType === 9 ? e.body : e.nodeName === "HTML" ? e.ownerDocument.body : e, t.stateNode), na(e)) : Up(We, t.stateNode));
        break;
      case 4:
        r = We, o = zn, We = t.stateNode.containerInfo, zn = !0, lt(e, n, t), We = r, zn = o;
        break;
      case 0:
      case 11:
      case 14:
      case 15:
        pr(2, t, n), Pe || pr(4, t, n), lt(e, n, t);
        break;
      case 1:
        Pe || (vn(t, n), r = t.stateNode, typeof r.componentWillUnmount == "function" && If(t, n, r)), lt(e, n, t);
        break;
      case 21:
        lt(e, n, t);
        break;
      case 22:
        Pe = (r = Pe) || t.memoizedState !== null, lt(e, n, t), Pe = r;
        break;
      case 30:
        vn(t, n), lt(e, n, t);
        break;
      case 7:
        Pe || vn(t, n), lt(e, n, t);
        break;
      default:
        lt(e, n, t);
    }
  }
  function ep(e, n) {
    if (n.memoizedState === null && (e = n.alternate, e !== null && (e = e.memoizedState, e !== null))) {
      e = e.dehydrated;
      try {
        na(e);
      } catch (t) {
        je(n, n.return, t);
      }
    }
  }
  function np(e, n) {
    if (n.memoizedState === null && (e = n.alternate, e !== null && (e = e.memoizedState, e !== null && (e = e.dehydrated, e !== null)))) try {
      na(e);
    } catch (t) {
      je(n, n.return, t);
    }
  }
  function xg(e) {
    switch (e.tag) {
      case 31:
      case 13:
      case 19:
        var n = e.stateNode;
        return n === null && (n = e.stateNode = new Qf()), n;
      case 22:
        return e = e.stateNode, n = e._retryCache, n === null && (n = e._retryCache = new Qf()), n;
      default:
        throw Error(u(435, e.tag));
    }
  }
  function Xs(e, n) {
    var t = xg(e);
    n.forEach(function(r) {
      if (!t.has(r)) {
        t.add(r);
        var o = Lg.bind(null, e, r);
        r.then(o, o);
      }
    });
  }
  function Dn(e, n, t) {
    var r = n.deletions;
    if (r !== null) for (var o = 0; o < r.length; o++) {
      var a = r[o], i = e, c = n, p = c;
      e: for (; p !== null; ) {
        switch (p.tag) {
          case 27:
            if (kr(p.type)) {
              We = p.stateNode, zn = !1;
              break e;
            }
            break;
          case 5:
            We = p.stateNode, zn = !1;
            break e;
          case 3:
          case 4:
            We = p.stateNode.containerInfo, zn = !0;
            break e;
        }
        p = p.return;
      }
      if (We === null) throw Error(u(160));
      Zf(i, c, a), We = null, zn = !1, i = a.alternate, i !== null && (i.return = null), a.return = null;
    }
    if (n.subtreeFlags & 13886) for (n = n.child; n !== null; ) tp(n, e, t), n = n.sibling;
  }
  var ct = null;
  function tp(e, n, t) {
    var r = e.alternate, o = e.flags;
    switch (e.tag) {
      case 0:
      case 11:
      case 14:
      case 15:
        if (o & 4 && (r = e.updateQueue, r = r !== null ? r.events : null, r !== null)) for (var a = 0; a < r.length; a++) {
          var i = r[a];
          i.ref.impl = i.nextImpl;
        }
        Dn(n, e, t), Nn(e), o & 4 && (pr(3, e, e.return), Aa(3, e), pr(5, e, e.return));
        break;
      case 1:
        Dn(n, e, t), Nn(e), o & 512 && (Pe || r === null || vn(r, r.return)), o & 64 && dn && (e = e.updateQueue, e !== null && (n = e.callbacks, n !== null && (t = e.shared.hiddenCallbacks, e.shared.hiddenCallbacks = t === null ? n : t.concat(n))));
        break;
      case 26:
        if (a = ct, Dn(n, e, t), Nn(e), o & 512 && (Pe || r === null || vn(r, r.return)), o & 4) if (o = r !== null ? r.memoizedState : null, t = e.memoizedState, r === null) if (t === null) if (e.stateNode === null) if (dn) e.stateNode = Ip(e.type, e.memoizedProps, n.containerInfo, e);
        else {
          e: {
            n = e.type, t = e.memoizedProps, o = a.ownerDocument || a;
            n: switch (n) {
              case "title":
                r = o.getElementsByTagName("title")[0], (!r || r[te] || r[nn] || r.namespaceURI === "http://www.w3.org/2000/svg" || r.hasAttribute("itemprop")) && (r = o.createElement(n), o.head.insertBefore(r, o.querySelector("head > title"))), yn(r, n, t), r[nn] = e, ln(r), n = r;
                break e;
              case "link":
                if (a = lm("link", "href", o).get(n + (t.href || ""))) {
                  for (i = 0; i < a.length; i++) if (r = a[i], r.getAttribute("href") === (t.href == null || t.href === "" ? null : t.href) && r.getAttribute("rel") === (t.rel == null ? null : t.rel) && r.getAttribute("title") === (t.title == null ? null : t.title) && r.getAttribute("crossorigin") === (t.crossOrigin == null ? null : t.crossOrigin)) {
                    a.splice(i, 1);
                    break n;
                  }
                }
                r = o.createElement(n), yn(r, n, t), o.head.appendChild(r);
                break;
              case "meta":
                if (a = lm("meta", "content", o).get(n + (t.content || ""))) {
                  for (i = 0; i < a.length; i++) if (r = a[i], r.getAttribute("content") === (t.content == null ? null : "" + t.content) && r.getAttribute("name") === (t.name == null ? null : t.name) && r.getAttribute("property") === (t.property == null ? null : t.property) && r.getAttribute("http-equiv") === (t.httpEquiv == null ? null : t.httpEquiv) && r.getAttribute("charset") === (t.charSet == null ? null : t.charSet)) {
                    a.splice(i, 1);
                    break n;
                  }
                }
                r = o.createElement(n), yn(r, n, t), o.head.appendChild(r);
                break;
              default:
                throw Error(u(468, n));
            }
            r[nn] = e, ln(r), n = r;
          }
          e.stateNode = n;
        }
        else dn || Jl(a, e.type, e.stateNode);
        else e.stateNode = um(a, t, e.memoizedProps);
        else o !== t ? (o === null ? (n = r.stateNode, n === null || Pe || n.parentNode.removeChild(n)) : o.count--, t === null ? dn || Jl(a, e.type, e.stateNode) : um(a, t, e.memoizedProps)) : t === null && e.stateNode !== null && tl(e, e.memoizedProps, r.memoizedProps);
        break;
      case 27:
        Dn(n, e, t), Nn(e), o & 512 && (Pe || r === null || vn(r, r.return)), r !== null && o & 4 && tl(e, e.memoizedProps, r.memoizedProps);
        break;
      case 5:
        if (a = _t, _t = !1, Dn(n, e, t), _t = a, Nn(e), o & 512 && (Pe || r === null || vn(r, r.return)), e.flags & 32) {
          n = e.stateNode;
          try {
            yo(n, ""), Ae = !0;
          } catch (x) {
            je(e, e.return, x);
          }
        }
        o & 4 && e.stateNode != null && (n = e.memoizedProps, tl(e, n, r !== null ? r.memoizedProps : n)), o & 1024 && (cl = !0);
        break;
      case 6:
        if (Dn(n, e, t), Nn(e), o & 4) {
          if (e.stateNode === null) throw Error(u(162));
          n = e.memoizedProps, t = e.stateNode;
          try {
            t.nodeValue = n, Ae = !0;
          } catch (x) {
            je(e, e.return, x);
          }
        }
        break;
      case 3:
        if (Ae = !1, di = null, a = ct, ct = $a(n.containerInfo), Dn(n, e, t), ct = a, Nn(e), o & 4 && r !== null && r.memoizedState.isDehydrated) try {
          na(n.containerInfo);
        } catch (x) {
          je(e, e.return, x);
        }
        cl && (cl = !1, rp(e)), Ae = !1;
        break;
      case 4:
        o = _t, _t = dn, r = Ec(), a = ct, ct = $a(e.stateNode.containerInfo), Dn(n, e, t), Nn(e), ct = a, Ae && Pa && (Qs = !0), Ae = r, _t = o;
        break;
      case 12:
        Dn(n, e, t), Nn(e);
        break;
      case 31:
        Dn(n, e, t), Nn(e), o & 4 && (n = e.updateQueue, n !== null && (e.updateQueue = null, Xs(e, n)));
        break;
      case 13:
        Dn(n, e, t), Nn(e), e.child.flags & 8192 && e.memoizedState !== null != (r !== null && r.memoizedState !== null) && (Zs = wn()), o & 4 && (n = e.updateQueue, n !== null && (e.updateQueue = null, Xs(e, n)));
        break;
      case 22:
        a = e.memoizedState !== null, i = r !== null && r.memoizedState !== null;
        var c = dn, p = Pe, k = _t;
        dn = c || a, _t = k || a, Pe = p || i, Dn(n, e, t), Pe = p, _t = k, dn = c, Nn(e), o & 8192 && (n = e.stateNode, n._visibility = a ? n._visibility & -2 : n._visibility | 1, !a || r === null || i || dn || Pe || (n = i || Pe, t = dn, r = Pe, dn = a || dn, Pe = n, mr(e, 2), dn = t, Pe = r), !a && _t || fl(e, a)), o & 4 && (n = e.updateQueue, n !== null && (t = n.retryQueue, t !== null && (n.retryQueue = null, Xs(e, t))));
        break;
      case 19:
        Dn(n, e, t), Nn(e), o & 4 && (n = e.updateQueue, n !== null && (e.updateQueue = null, Xs(e, n)));
        break;
      case 30:
        o & 512 && (Pe || r === null || vn(r, r.return)), o = Ec(), a = Pa, i = (t & 335544064) === t, c = e.memoizedProps, Pa = i && Ot(c.default, c.update) !== "none", Dn(n, e, t), Nn(e), i && r !== null && Ae && (e.flags |= 4), Pa = a, Ae = o;
        break;
      case 21:
        break;
      case 7:
        o & 512 && (Pe || r === null || vn(r, r.return)), r && r.stateNode !== null && (r.stateNode._fragmentFiber = e);
      default:
        Dn(n, e, t), Nn(e);
    }
  }
  function Nn(e) {
    var n = e.flags;
    if (n & 2) {
      try {
        for (var t, r = e.return; r !== null; ) {
          if ($f(r)) {
            t = r;
            break;
          }
          r = r.return;
        }
        r = null;
        for (var o = e.return; o !== null; ) {
          if (el(o)) {
            var a = o.stateNode;
            r === null ? r = [a] : r.push(a);
          }
          if (Zu(o)) break;
          o = o.return;
        }
        var i = r;
        if (t == null) throw Error(u(160));
        switch (t.tag) {
          case 27:
            var c = t.stateNode, p = rl(e);
            Hs(e, p, c, i);
            break;
          case 5:
            var k = t.stateNode;
            t.flags & 32 && (yo(k, ""), t.flags &= -33);
            var x = rl(e);
            Hs(e, x, k, i);
            break;
          case 3:
          case 4:
            var A = t.stateNode.containerInfo, v = rl(e);
            ol(e, v, A, i);
            break;
          default:
            throw Error(u(161));
        }
      } catch (S) {
        je(e, e.return, S);
      }
      e.flags &= -3;
    }
    n & 4096 && (e.flags &= -4097);
  }
  function rp(e) {
    if (e.subtreeFlags & 1024) for (e = e.child; e !== null; ) {
      var n = e;
      rp(n), n.tag === 5 && n.flags & 1024 && (n = n.stateNode, ea = !0, n.reset(), ea = !1), e = e.sibling;
    }
  }
  function To(e, n) {
    if (n.subtreeFlags & 9270) for (n = n.child; n !== null; ) op(n, e), n = n.sibling;
    else Gf(n);
  }
  function op(e, n) {
    var t = e.alternate;
    if (t === null) al(e, !1);
    else switch (e.tag) {
      case 3:
        if (dl = St = !1, Vf(), To(n, e), !St && !Qs) {
          if (e = wt, e !== null) for (var r = 0; r < e.length; r += 3) {
            t = e[r];
            var o = e[r + 1];
            Hp(t, e[r + 2]), t = t.ownerDocument.documentElement, t !== null && t.animate({ opacity: [0, 0], pointerEvents: ["none", "none"] }, { duration: 0, fill: "forwards", pseudoElement: "::view-transition-group(" + o + ")" });
          }
          e = n.containerInfo, e = e.nodeType === 9 ? e.documentElement : e.ownerDocument.documentElement, e !== null && e.style.viewTransitionName === "" && (e.style.viewTransitionName = "none", e.animate({ opacity: [0, 0], pointerEvents: ["none", "none"] }, { duration: 0, fill: "forwards", pseudoElement: "::view-transition-group(root)" }), e.animate({ width: [0, 0], height: [0, 0] }, { duration: 0, fill: "forwards", pseudoElement: "::view-transition" })), dl = !0;
        }
        wt = null;
        break;
      case 5:
        To(n, e);
        break;
      case 4:
        r = St, St = !1, To(n, e), St && (Qs = !0), St = r;
        break;
      case 22:
        e.memoizedState === null && (t.memoizedState !== null ? al(e, !1) : To(n, e));
        break;
      case 30:
        r = St, o = Vf(), St = !1, To(n, e), St && (e.flags |= 4);
        var a = e.memoizedProps, i = e.stateNode;
        n = Mt(a, i), i = Mt(t.memoizedProps, i);
        var c = Ot(a.default, a.update);
        c === "none" ? n = !1 : (a = t.memoizedState, t.memoizedState = null, t = e.child, Pn = 0, n = ll(e, t, n, i, c, a, !0), Pn !== (a === null ? 0 : a.length) && (e.flags |= 32)), (e.flags & 4) !== 0 && n ? (Vo(e, e.memoizedProps.onUpdate), wt = o) : o !== null && (o.push.apply(o, wt), wt = o), St = (e.flags & 32) !== 0 ? !0 : r;
        break;
      default:
        To(n, e);
    }
  }
  function Ct(e, n) {
    if (n.subtreeFlags & 8772) for (n = n.child; n !== null; ) Yf(e, n.alternate, n), n = n.sibling;
  }
  function mr(e, n) {
    for (e = e.child; e !== null; ) {
      var t = e, r = n;
      switch (t.tag) {
        case 0:
        case 11:
        case 14:
        case 15:
          pr(4, t, t.return), mr(t, r);
          break;
        case 1:
          vn(t, t.return);
          var o = t.stateNode;
          typeof o.componentWillUnmount == "function" && If(t, t.return, o), mr(t, r);
          break;
        case 27:
          (r & 2) !== 0 && rm(t.stateNode, t.type, t.memoizedProps);
        case 5:
          vn(t, t.return), t.tag !== 5 && t.tag !== 27 || Ba(t), mr(t, r);
          break;
        case 6:
          Ba(t);
          break;
        case 26:
          vn(t, t.return), o = t.stateNode, t.memoizedState !== null || o === null || Pe || o.parentNode.removeChild(o), mr(t, r);
          break;
        case 22:
          t.memoizedState === null && mr(t, r);
          break;
        case 30:
          vn(t, t.return), mr(t, r);
          break;
        case 7:
          vn(t, t.return);
        default:
          mr(t, r);
      }
      e = e.sibling;
    }
  }
  function dt(e, n, t) {
    for (t = (n.subtreeFlags & 8772) !== 0 ? t : t & -2, n = n.child; n !== null; ) {
      var r = n.alternate, o = e, a = n, i = a.flags, c = (t & 1) !== 0;
      switch (a.tag) {
        case 0:
        case 11:
        case 15:
          dt(o, a, t), Aa(4, a);
          break;
        case 1:
          if (dt(o, a, t), r = a, o = r.stateNode, typeof o.componentDidMount == "function") try {
            o.componentDidMount();
          } catch (x) {
            je(r, r.return, x);
          }
          if (r = a, o = r.updateQueue, o !== null) {
            var p = r.stateNode;
            try {
              var k = o.shared.hiddenCallbacks;
              if (k !== null) for (o.shared.hiddenCallbacks = null, o = 0; o < k.length; o++) Cd(k[o], p);
            } catch (x) {
              je(r, r.return, x);
            }
          }
          c && i & 64 && Lf(a), kt(a, a.return);
          break;
        case 27:
          (t & 2) !== 0 && Uf(a);
        case 5:
          a.tag !== 5 && a.tag !== 27 || Rf(a), dt(o, a, t), c && r === null && i & 4 && nl(a), kt(a, a.return);
          break;
        case 6:
          Rf(a);
          break;
        case 26:
          p = a.stateNode, a.memoizedState !== null || p === null || dn || Jl($a(p.ownerDocument), a.type, p), dt(o, a, t), c && r === null && i & 4 && nl(a), kt(a, a.return);
          break;
        case 12:
          dt(o, a, t);
          break;
        case 31:
          dt(o, a, t), c && i & 4 && ep(o, a);
          break;
        case 13:
          dt(o, a, t), c && i & 4 && np(o, a);
          break;
        case 22:
          a.memoizedState === null && dt(o, a, t), kt(a, a.return);
          break;
        case 30:
          dt(o, a, t), kt(a, a.return);
          break;
        case 7:
          kt(a, a.return);
        default:
          dt(o, a, t);
      }
      n = n.sibling;
    }
  }
  function ml(e, n) {
    var t = null;
    e !== null && e.memoizedState !== null && e.memoizedState.cachePool !== null && (t = e.memoizedState.cachePool.pool), e = null, n.memoizedState !== null && n.memoizedState.cachePool !== null && (e = n.memoizedState.cachePool.pool), e !== t && (e != null && e.refCount++, t != null && va(t));
  }
  function hl(e, n) {
    e = null, n.alternate !== null && (e = n.alternate.memoizedState.cache), n = n.memoizedState.cache, n !== e && (n.refCount++, e != null && va(e));
  }
  function nt(e, n, t, r) {
    var o = (t & 335544064) === t;
    if (n.subtreeFlags & (o ? 10262 : 10256)) for (n = n.child; n !== null; ) ap(e, n, t, r), n = n.sibling;
    else o && Wf(n);
  }
  function ap(e, n, t, r) {
    var o = (t & 335544064) === t;
    o && n.alternate === null && n.return !== null && n.return.alternate !== null && Gs(n);
    var a = n.flags;
    switch (n.tag) {
      case 0:
      case 11:
      case 15:
        nt(e, n, t, r), a & 2048 && Aa(9, n);
        break;
      case 1:
        nt(e, n, t, r);
        break;
      case 3:
        nt(e, n, t, r), o && dl && (e = e.containerInfo, e = e.nodeType === 9 ? e.body : e.nodeName === "HTML" ? e.ownerDocument.body : e, e.style.viewTransitionName === "root" && (e.style.viewTransitionName = ""), e = e.ownerDocument.documentElement, e !== null && e.style.viewTransitionName === "none" && (e.style.viewTransitionName = "")), a & 2048 && (a = null, n.alternate !== null && (a = n.alternate.memoizedState.cache), n = n.memoizedState.cache, n !== a && (n.refCount++, a != null && va(a)));
        break;
      case 12:
        if (a & 2048) {
          nt(e, n, t, r), a = n.stateNode;
          try {
            var i = n.memoizedProps, c = i.id, p = i.onPostCommit;
            typeof p == "function" && p(c, n.alternate === null ? "mount" : "update", a.passiveEffectDuration, -0);
          } catch (k) {
            je(n, n.return, k);
          }
        } else nt(e, n, t, r);
        break;
      case 31:
        nt(e, n, t, r);
        break;
      case 13:
        nt(e, n, t, r);
        break;
      case 23:
        break;
      case 22:
        i = n.stateNode, c = n.alternate, n.memoizedState !== null ? (o && c !== null && c.memoizedState === null && Gs(c), i._visibility & 2 ? nt(e, n, t, r) : za(e, n)) : (o && c !== null && c.memoizedState !== null && Gs(n), i._visibility & 2 ? nt(e, n, t, r) : (i._visibility |= 2, Lo(e, n, t, r, (n.subtreeFlags & 10256) !== 0 || !1))), a & 2048 && ml(c, n);
        break;
      case 24:
        nt(e, n, t, r), a & 2048 && hl(n.alternate, n);
        break;
      case 30:
        o && (a = n.alternate, a !== null && (Et(a.child, !0), Et(n.child, !0))), nt(e, n, t, r);
        break;
      default:
        nt(e, n, t, r);
    }
  }
  function Lo(e, n, t, r, o) {
    for (o = o && ((n.subtreeFlags & 10256) !== 0 || !1), n = n.child; n !== null; ) {
      var a = e, i = n, c = t, p = r, k = i.flags;
      switch (i.tag) {
        case 0:
        case 11:
        case 15:
          Lo(a, i, c, p, o), Aa(8, i);
          break;
        case 23:
          break;
        case 22:
          var x = i.stateNode;
          i.memoizedState !== null ? x._visibility & 2 ? Lo(a, i, c, p, o) : za(a, i) : (x._visibility |= 2, Lo(a, i, c, p, o)), o && k & 2048 && ml(i.alternate, i);
          break;
        case 24:
          Lo(a, i, c, p, o), o && k & 2048 && hl(i.alternate, i);
          break;
        default:
          Lo(a, i, c, p, o);
      }
      n = n.sibling;
    }
  }
  function za(e, n) {
    if (n.subtreeFlags & 10256) for (n = n.child; n !== null; ) {
      var t = e, r = n, o = r.flags;
      switch (r.tag) {
        case 22:
          za(t, r), o & 2048 && ml(r.alternate, r);
          break;
        case 24:
          za(t, r), o & 2048 && hl(r.alternate, r);
          break;
        default:
          za(t, r);
      }
      n = n.sibling;
    }
  }
  var Qr = 8192;
  function Yr(e, n, t) {
    if (e.subtreeFlags & Qr) for (e = e.child; e !== null; ) sp(e, n, t), e = e.sibling;
  }
  function sp(e, n, t) {
    switch (e.tag) {
      case 26:
        Yr(e, n, t), e.flags & Qr && (e.memoizedState !== null ? Pv(t, ct, e.memoizedState, e.memoizedProps) : (e = e.stateNode, (n & 335544128) === n && pm(t, e)));
        break;
      case 5:
        Yr(e, n, t), e.flags & Qr && (e = e.stateNode, (n & 335544128) === n && pm(t, e));
        break;
      case 3:
      case 4:
        var r = ct;
        ct = $a(e.stateNode.containerInfo), Yr(e, n, t), ct = r;
        break;
      case 22:
        e.memoizedState === null && (r = e.alternate, r !== null && r.memoizedState !== null ? (r = Qr, Qr = 16777216, Yr(e, n, t), Qr = r) : Yr(e, n, t));
        break;
      case 30:
        if ((e.flags & Qr) !== 0 && (r = e.memoizedProps.name, r != null && r !== "auto")) {
          var o = e.stateNode;
          o.paired = null, $n === null && ($n = /* @__PURE__ */ new Map()), $n.set(r, o);
        }
        Yr(e, n, t);
        break;
      default:
        Yr(e, n, t);
    }
  }
  function ip(e) {
    var n = e.alternate;
    if (n !== null && (e = n.child, e !== null)) {
      n.child = null;
      do
        n = e.sibling, e.sibling = null, e = n;
      while (e !== null);
    }
  }
  function Ma(e) {
    var n = e.deletions;
    if ((e.flags & 16) !== 0) {
      if (n !== null) for (var t = 0; t < n.length; t++) {
        var r = n[t];
        fn = r, lp(r, e);
      }
      ip(e);
    }
    if (e.subtreeFlags & 10256) for (e = e.child; e !== null; ) up(e), e = e.sibling;
  }
  function up(e) {
    switch (e.tag) {
      case 0:
      case 11:
      case 15:
        Ma(e), e.flags & 2048 && pr(9, e, e.return);
        break;
      case 3:
        Ma(e);
        break;
      case 12:
        Ma(e);
        break;
      case 22:
        var n = e.stateNode;
        e.memoizedState !== null && n._visibility & 2 && (e.return === null || e.return.tag !== 13) ? (n._visibility &= -3, Js(e)) : Ma(e);
        break;
      default:
        Ma(e);
    }
  }
  function Js(e) {
    var n = e.deletions;
    if ((e.flags & 16) !== 0) {
      if (n !== null) for (var t = 0; t < n.length; t++) {
        var r = n[t];
        fn = r, lp(r, e);
      }
      ip(e);
    }
    for (e = e.child; e !== null; ) {
      switch (n = e, n.tag) {
        case 0:
        case 11:
        case 15:
          pr(8, n, n.return), Js(n);
          break;
        case 22:
          t = n.stateNode, t._visibility & 2 && (t._visibility &= -3, Js(n));
          break;
        default:
          Js(n);
      }
      e = e.sibling;
    }
  }
  function lp(e, n) {
    for (; fn !== null; ) {
      var t = fn;
      switch (t.tag) {
        case 0:
        case 11:
        case 15:
          pr(8, t, n);
          break;
        case 23:
        case 22:
          if (t.memoizedState !== null && t.memoizedState.cachePool !== null) {
            var r = t.memoizedState.cachePool.pool;
            r != null && r.refCount++;
          }
          break;
        case 24:
          va(t.memoizedState.cache);
      }
      if (r = t.child, r !== null) r.return = t, fn = r;
      else e: for (t = e; fn !== null; ) {
        r = fn;
        var o = r.sibling, a = r.return;
        if (Jf(r), r === t) {
          fn = null;
          break e;
        }
        if (o !== null) {
          o.return = a, fn = o;
          break e;
        }
        fn = a;
      }
    }
  }
  var Fg = { getCacheForType: function(e) {
    var n = mn(tn), t = n.data.get(e);
    return t === void 0 && (t = e(), n.data.set(e, t)), t;
  }, cacheSignal: function() {
    return mn(tn).controller.signal;
  } }, Dg = typeof WeakMap == "function" ? WeakMap : Map, Be = 0, $e = null, we = null, Ce = 0, Oe = 0, Un = null, hr = !1, Io = !1, gl = !1, Vt = 0, Je = 0, gr = 0, Xr = 0, vl = 0, qn = 0, Ro = 0, Oa = null, Mn = null, yl = !1, Zs = 0, cp = 0, ei = 1 / 0, ni = null, vr = null, Qe = 0, ft = null, Jr = null, xt = 0, bl = 0, kl = null, dp = null, $o = null, Uo = null, qo = null, ja = 0, ti = null;
  function Vn() {
    return (Be & 2) !== 0 && Ce !== 0 ? Ce & -Ce : U.T !== null ? Al() : oa();
  }
  function fp() {
    if (qn === 0) if ((Ce & 536870912) === 0 || ye) {
      var e = lo;
      lo <<= 1, (lo & 3932160) === 0 && (lo = 262144), qn = e;
    } else qn = 536870912;
    return e = hn.current, e !== null && (e.flags |= 32), qn;
  }
  function Vo(e, n) {
    if (n != null) {
      var t = e.stateNode, r = t.ref;
      r === null && (r = t.ref = Kp(Mt(e.memoizedProps, t))), Uo === null && (Uo = []), Uo.push(n.bind(null, r));
    }
  }
  function On(e, n, t) {
    (e === $e && (Oe === 2 || Oe === 9) || e.cancelPendingCommit !== null) && (Ho(e, 0), yr(e, Ce, qn, !1)), Br(e, t), ((Be & 2) === 0 || e !== $e) && (e === $e && ((Be & 2) === 0 && (Xr |= t), Je === 4 && yr(e, Ce, qn, !1)), Ft(e));
  }
  function pp(e, n, t) {
    if ((Be & 6) !== 0) throw Error(u(327));
    var r = !t && (n & 127) === 0 && (n & e.expiredLanes) === 0 || Ar(e, n), o = r ? Bg(e, n) : El(e, n, !0), a = r;
    do {
      if (o === 0) {
        Io && !r && yr(e, n, 0, !1);
        break;
      } else {
        if (t = e.current.alternate, a && !Ng(t)) {
          o = El(e, n, !1), a = !1;
          continue;
        }
        if (o === 2) {
          if (a = n, e.errorRecoveryDisabledLanes & a) var i = 0;
          else i = e.pendingLanes & -536870913, i = i !== 0 ? i : i & 536870912 ? 536870912 : 0;
          if (i !== 0) {
            n = i;
            e: {
              var c = e;
              o = Oa;
              var p = c.current.memoizedState.isDehydrated;
              if (p && (Ho(c, i).flags |= 256), i = El(c, i, !1), i !== 2 && i !== 6) {
                if (gl && !p) {
                  c.errorRecoveryDisabledLanes |= a, Xr |= a, o = 4;
                  break e;
                }
                a = Mn, Mn = o, a !== null && (Mn === null ? Mn = a : Mn.push.apply(Mn, a));
              }
              o = i;
            }
            if (a = !1, o !== 2) continue;
          }
        }
        if (o === 1) {
          Ho(e, 0), yr(e, n, 0, !0);
          break;
        }
        e: {
          switch (r = e, a = o, a) {
            case 0:
            case 1:
              throw Error(u(345));
            case 4:
              if ((n & 4194048) !== n && (n & 62914560) !== n) break;
            case 6:
              yr(r, n, qn, !hr);
              break e;
            case 2:
              Mn = null;
              break;
            case 3:
            case 5:
              break;
            default:
              throw Error(u(329));
          }
          if ((n & 62914560) === n && (o = Zs + 300 - wn(), 10 < o)) {
            if (yr(r, n, qn, !hr), fo(r, 0, !0) !== 0) break e;
            xt = n, r.timeoutHandle = $l(mp.bind(null, r, t, Mn, ni, yl, n, qn, Xr, Ro, hr, a, "Throttled", -0, 0), o);
            break e;
          }
          mp(r, t, Mn, ni, yl, n, qn, Xr, Ro, hr, a, null, -0, 0);
        }
      }
      break;
    } while (!0);
    Ft(e);
  }
  function mp(e, n, t, r, o, a, i, c, p, k, x, A, v, S) {
    e.timeoutHandle = -1;
    var L = n.subtreeFlags, G = (a & 335544064) === a;
    if (A = null, (G || L & 8192 || (L & 16785408) === 16785408) && (A = { stylesheets: null, count: 0, imgCount: 0, imgBytes: 0, suspenseyImages: [], waitingForImages: !0, waitingForViewTransition: !1, unsuspend: vt }, $n = null, sp(n, a, A), G && (L = A, G = e.containerInfo, G = (G.nodeType === 9 ? G : G.ownerDocument).__reactViewTransition, G != null && (L.count++, L.waitingForViewTransition = !0, L = Va.bind(L), G.finished.then(L, L))), L = (a & 62914560) === a ? Zs - wn() : (a & 4194048) === a ? cp - wn() : 0, L = zv(A, L), L !== null)) {
      xt = a, e.cancelPendingCommit = L(Ep.bind(null, e, n, a, t, r, o, i, c, p, k, x, A, null, v, S)), yr(e, a, i, !k);
      return;
    }
    Ep(e, n, a, t, r, o, i, c, p, k, x, A);
  }
  function Ng(e) {
    for (var n = e; ; ) {
      var t = n.tag;
      if ((t === 0 || t === 11 || t === 15) && n.flags & 16384 && (t = n.updateQueue, t !== null && (t = t.stores, t !== null))) for (var r = 0; r < t.length; r++) {
        var o = t[r], a = o.getSnapshot;
        o = o.value;
        try {
          if (!In(a(), o)) return !1;
        } catch {
          return !1;
        }
      }
      if (t = n.child, n.subtreeFlags & 16384 && t !== null) t.return = n, n = t;
      else {
        if (n === e) break;
        for (; n.sibling === null; ) {
          if (n.return === null || n.return === e) return !0;
          n = n.return;
        }
        n.sibling.return = n.return, n = n.sibling;
      }
    }
    return !0;
  }
  function yr(e, n, t, r) {
    n = Ja(e, n), n &= ~vl, n &= ~Xr, e.suspendedLanes |= n, e.pingedLanes &= ~n, r && (e.warmLanes |= n), r = e.expirationTimes;
    for (var o = n; 0 < o; ) {
      var a = 31 - Sn(o), i = 1 << a;
      r[a] = -1, o &= ~i;
    }
    t !== 0 && Za(e, t, n);
  }
  function ri() {
    return (Be & 6) === 0 ? (Ta(0), !1) : !0;
  }
  function wl() {
    if (we !== null) {
      if (Oe === 0) var e = we.return;
      else e = we, Lt = Ir = null, Du(e), Bo = null, ka = 0, e = we;
      for (; e !== null; ) Tf(e.alternate, e), e = e.return;
      we = null;
    }
  }
  function Ho(e, n) {
    var t = e.timeoutHandle;
    return t !== -1 && (e.timeoutHandle = -1, Zg(t)), t = e.cancelPendingCommit, t !== null && (e.cancelPendingCommit = null, t()), xt = 0, wl(), $e = e, we = t = jt(e.current, null), Ce = n, Oe = 0, Un = null, hr = !1, Io = Ar(e, n), gl = !1, Ro = qn = vl = Xr = gr = Je = 0, Mn = Oa = null, yl = !1, Vt = Ja(e, n), fs(), t;
  }
  function hp(e, n) {
    pe = null, U.H = Ts, n === Ao || n === _s ? (n = wd(), Oe = 3) : n === hu ? (n = wd(), Oe = 4) : Oe = n === qu ? 8 : n !== null && typeof n == "object" && typeof n.then == "function" ? 6 : 1, Un = n, we === null && (Je = 1, Ls(e, Xn(n, e.current)));
  }
  function gp() {
    var e = hn.current;
    return e === null ? !0 : (Ce & 4194048) === Ce ? xn === null : (Ce & 62914560) === Ce || (Ce & 536870912) !== 0 ? e === xn : !1;
  }
  function vp() {
    var e = U.H;
    return U.H = Ts, e === null ? Ts : e;
  }
  function yp() {
    var e = U.A;
    return U.A = Fg, e;
  }
  function oi() {
    Je = 4, hr || (Ce & 4194048) !== Ce && hn.current !== null || (Io = !0), (gr & 134217727) === 0 && (Xr & 134217727) === 0 || $e === null || yr($e, Ce, qn, !1);
  }
  function El(e, n, t) {
    var r = Be;
    Be |= 2;
    var o = vp(), a = yp();
    ($e !== e || Ce !== n) && (ni = null, Ho(e, n)), n = !1;
    var i = Je;
    e: do
      try {
        if (Oe !== 0 && we !== null) {
          var c = we, p = Un;
          switch (Oe) {
            case 8:
              wl(), i = 6;
              break e;
            case 3:
            case 2:
            case 9:
            case 6:
              hn.current === null && (n = !0);
              var k = Oe;
              if (Oe = 0, Un = null, Ko(e, c, p, k), t && Io) {
                i = 0;
                break e;
              }
              break;
            default:
              k = Oe, Oe = 0, Un = null, Ko(e, c, p, k);
          }
        }
        Ag(), i = Je;
        break;
      } catch (x) {
        hp(e, x);
      }
    while (!0);
    return n && e.shellSuspendCounter++, Lt = Ir = null, Be = r, U.H = o, U.A = a, we === null && ($e = null, Ce = 0, fs()), i;
  }
  function Ag() {
    for (; we !== null; ) bp(we);
  }
  function Bg(e, n) {
    var t = Be;
    Be |= 2;
    var r = vp(), o = yp();
    $e !== e || Ce !== n ? (ni = null, ei = wn() + 500, Ho(e, n)) : Io = Ar(e, n);
    e: do
      try {
        if (Oe !== 0 && we !== null) {
          n = we;
          var a = Un;
          n: switch (Oe) {
            case 1:
              Oe = 0, Un = null, Ko(e, n, a, 1);
              break;
            case 2:
            case 9:
              if (bd(a)) {
                Oe = 0, Un = null, kp(n);
                break;
              }
              n = function() {
                Oe !== 2 && Oe !== 9 || $e !== e || (Oe = 7), Ft(e);
              }, a.then(n, n);
              break e;
            case 3:
              Oe = 7;
              break e;
            case 4:
              Oe = 5;
              break e;
            case 7:
              bd(a) ? (Oe = 0, Un = null, kp(n)) : (Oe = 0, Un = null, Ko(e, n, a, 7));
              break;
            case 5:
              var i = null;
              switch (we.tag) {
                case 26:
                  i = we.memoizedState;
                case 5:
                case 27:
                  var c = we;
                  if (i ? dm(i) : c.stateNode.complete) {
                    Oe = 0, Un = null;
                    var p = c.sibling;
                    if (p !== null) we = p;
                    else {
                      var k = c.return;
                      k !== null ? (we = k, ai(k)) : we = null;
                    }
                    break n;
                  }
              }
              Oe = 0, Un = null, Ko(e, n, a, 5);
              break;
            case 6:
              Oe = 0, Un = null, Ko(e, n, a, 6);
              break;
            case 8:
              wl(), Je = 6;
              break e;
            default:
              throw Error(u(462));
          }
        }
        Pg();
        break;
      } catch (x) {
        hp(e, x);
      }
    while (!0);
    return Lt = Ir = null, U.H = r, U.A = o, Be = t, we !== null ? 0 : ($e = null, Ce = 0, fs(), Je);
  }
  function Pg() {
    for (; we !== null && !ta(); ) bp(we);
  }
  function bp(e) {
    var n = Of(e.alternate, e, Vt);
    e.memoizedProps = e.pendingProps, n === null ? ai(e) : we = n;
  }
  function kp(e) {
    var n = e, t = n.alternate;
    switch (n.tag) {
      case 15:
      case 0:
        n = Df(t, n, n.pendingProps, n.type, void 0, Ce);
        break;
      case 11:
        n = Df(t, n, n.pendingProps, n.type.render, n.ref, Ce);
        break;
      case 5:
        Du(n);
        var r = n;
        r === cn && (ye ? (ys(r), r.tag === 5 && r.stateNode != null && (qe = r.stateNode)) : (ys(r), ye = !0));
      default:
        Tf(t, n), n = we = ud(n, Vt), n = Of(t, n, Vt);
    }
    e.memoizedProps = e.pendingProps, n === null ? ai(e) : we = n;
  }
  function Ko(e, n, t, r) {
    Lt = Ir = null, Du(n), Bo = null, ka = 0;
    var o = n.return;
    try {
      if (bg(e, o, n, t, Ce)) {
        Je = 1, Ls(e, Xn(t, e.current)), we = null;
        return;
      }
    } catch (a) {
      if (o !== null) throw we = o, a;
      Je = 1, Ls(e, Xn(t, e.current)), we = null;
      return;
    }
    n.flags & 32768 ? (ye || r === 1 ? e = !0 : Io || (Ce & 536870912) !== 0 ? e = !1 : (hr = e = !0, (r === 2 || r === 9 || r === 3 || r === 6) && (r = hn.current, r !== null && r.tag === 13 && (r.flags |= 16384))), wp(n, e)) : ai(n);
  }
  function ai(e) {
    var n = e;
    do {
      if ((n.flags & 32768) !== 0) {
        wp(n, hr);
        return;
      }
      e = n.return;
      var t = _g(n.alternate, n, Vt);
      if (t !== null) {
        we = t;
        return;
      }
      if (n = n.sibling, n !== null) {
        we = n;
        return;
      }
      we = n = e;
    } while (n !== null);
    Je === 0 && (Je = 5);
  }
  function wp(e, n) {
    do {
      var t = Sg(e.alternate, e);
      if (t !== null) {
        t.flags &= 32767, we = t;
        return;
      }
      if (t = e.return, t !== null && (t.flags |= 32768, t.subtreeFlags = 0, t.deletions = null), !n && (e = e.sibling, e !== null)) {
        we = e;
        return;
      }
      we = e = t;
    } while (e !== null);
    Je = 6, we = null;
  }
  function Ep(e, n, t, r, o, a, i, c, p, k, x, A) {
    e.cancelPendingCommit = null;
    do
      si();
    while (Qe !== 0);
    if ((Be & 6) !== 0) throw Error(u(327));
    if (n !== null) {
      if (n === e.current) throw Error(u(177));
      e === $e && (we = $e = null, Ce = 0), Jr = n, ft = e, xt = t, kl = o, dp = r, zg(e, n, t, i, c, p, A);
    }
  }
  function zg(e, n, t, r, o, a, i) {
    var c = n.lanes | n.childLanes;
    if (bl = c, c |= tu, zi(e, t, c, r, o, a), Uo = null, (t & 335544064) === t ? (qo = ig(e), r = 10262) : (qo = null, r = 10256), (n.subtreeFlags & r) !== 0 || (n.flags & r) !== 0 ? (e.callbackNode = null, e.callbackPriority = 0, Ig(io, function() {
      return xl(), null;
    })) : (e.callbackNode = null, e.callbackPriority = 0), Ks = !1, r = (n.flags & 13878) !== 0, (n.subtreeFlags & 13878) !== 0 || r) {
      r = U.T, U.T = null, o = se.p, se.p = 2, a = Be, Be |= 4;
      try {
        Cg(e, n, t);
      } finally {
        Be = a, se.p = o, U.T = r;
      }
    }
    Qe = 1, Ks ? $o = av(i, e.containerInfo, qo, _l, Sl, Og, Cl, xl, Mg) : (_l(), Sl(), Cl());
  }
  function Mg(e) {
    if (Qe !== 0) {
      var n = ft.onRecoverableError;
      n(e, { componentStack: null });
    }
  }
  function Og() {
    Qe === 3 && (Qe = 0, op(Jr, ft), Qe = 4);
  }
  function _l() {
    if (Qe === 1) {
      Qe = 0;
      var e = ft, n = Jr, t = xt, r = (n.flags & 13878) !== 0;
      if ((n.subtreeFlags & 13878) !== 0 || r) {
        r = U.T, U.T = null;
        var o = se.p;
        se.p = 2;
        var a = Be;
        Be |= 4;
        try {
          Pa = Qs = !1, tp(n, e, t), t = Ll;
          var i = Jc(e.containerInfo), c = t.focusedElem, p = t.selectionRange;
          if (i !== c && c && c.ownerDocument && Xc(c.ownerDocument.documentElement, c)) {
            if (p !== null && Xi(c)) {
              var k = p.start, x = p.end;
              if (x === void 0 && (x = k), "selectionStart" in c) c.selectionStart = k, c.selectionEnd = Math.min(x, c.value.length);
              else {
                var A = c.ownerDocument || document, v = A && A.defaultView || window;
                if (v.getSelection) {
                  var S = v.getSelection(), L = c.textContent.length, G = Math.min(p.start, L), me = p.end === void 0 ? G : Math.min(p.end, L);
                  !S.extend && G > me && (i = me, me = G, G = i);
                  var b = Yc(c, G), h = Yc(c, me);
                  if (b && h && (S.rangeCount !== 1 || S.anchorNode !== b.node || S.anchorOffset !== b.offset || S.focusNode !== h.node || S.focusOffset !== h.offset)) {
                    var _ = A.createRange();
                    _.setStart(b.node, b.offset), S.removeAllRanges(), G > me ? (S.addRange(_), S.extend(h.node, h.offset)) : (_.setEnd(h.node, h.offset), S.addRange(_));
                  }
                }
              }
            }
            for (A = [], S = c; S = S.parentNode; ) S.nodeType === 1 && A.push({ element: S, left: S.scrollLeft, top: S.scrollTop });
            for (typeof c.focus == "function" && c.focus(), c = 0; c < A.length; c++) {
              var N = A[c];
              N.element.scrollLeft = N.left, N.element.scrollTop = N.top;
            }
          }
          ea = !!Tl, Ll = Tl = null;
        } finally {
          Be = a, se.p = o, U.T = r;
        }
      }
      e.current = n, Qe = 2;
    }
  }
  function Sl() {
    if (Qe === 2) {
      Qe = 0;
      var e = ft, n = Jr, t = (n.flags & 8772) !== 0;
      if ((n.subtreeFlags & 8772) !== 0 || t) {
        t = U.T, U.T = null;
        var r = se.p;
        se.p = 2;
        var o = Be;
        Be |= 4;
        try {
          Yf(e, n.alternate, n);
        } finally {
          Be = o, se.p = r, U.T = t;
        }
      }
      Qe = 3;
    }
  }
  function Cl() {
    if (Qe === 4 || Qe === 3) {
      Qe = 0;
      var e = $o;
      $o = null, so();
      var n = ft, t = Jr, r = xt, o = dp, a = (r & 335544064) === r ? 10262 : 10256;
      if ((t.subtreeFlags & a) !== 0 || (t.flags & a) !== 0 ? Qe = 5 : (Qe = 0, Jr = ft = null, _p(n, n.pendingLanes)), a = n.pendingLanes, a === 0 && (vr = null), ho(r), t = t.stateNode, _n && typeof _n.onCommitFiberRoot == "function") try {
        _n.onCommitFiberRoot(Nr, t, void 0, (t.current.flags & 128) === 128);
      } catch {
      }
      if (o !== null) {
        t = U.T, a = se.p, se.p = 2, U.T = null;
        try {
          for (var i = n.onRecoverableError, c = 0; c < o.length; c++) {
            var p = o[c];
            i(p.value, { componentStack: p.stack });
          }
        } finally {
          U.T = t, se.p = a;
        }
      }
      if (o = Uo, i = qo, qo = null, o !== null && (Uo = null, i === null && (i = []), e !== null)) for (p = 0; p < o.length; p++) t = (0, o[p])(i), t !== void 0 && e.finished.finally(t);
      (xt & 3) !== 0 && si(), Ft(n), a = n.pendingLanes, (r & 261930) !== 0 && (a & 42) !== 0 ? n === ti ? ja++ : (ja = 0, ti = n) : (ja = 0, ti = null), Ta(0);
    }
  }
  function _p(e, n) {
    (e.pooledCacheLanes &= n) === 0 && (n = e.pooledCache, n != null && (e.pooledCache = null, va(n)));
  }
  function si() {
    return $o !== null && ($o.skipTransition(), $o = null), _l(), Sl(), Cl(), xl();
  }
  function xl() {
    if (Qe !== 5) return !1;
    var e = ft, n = bl;
    bl = 0;
    var t = ho(xt), r = U.T, o = se.p;
    try {
      se.p = 32 > t ? 32 : t, U.T = null, t = kl, kl = null;
      var a = ft, i = xt;
      if (Qe = 0, Jr = ft = null, xt = 0, (Be & 6) !== 0) throw Error(u(331));
      var c = Be;
      if (Be |= 4, up(a.current), ap(a, a.current, i, t), Be = c, Ta(0, !1), _n && typeof _n.onPostCommitFiberRoot == "function") try {
        _n.onPostCommitFiberRoot(Nr, a);
      } catch {
      }
      return !0;
    } finally {
      se.p = o, U.T = r, _p(e, n);
    }
  }
  function Sp(e, n, t) {
    n = Xn(t, n), n = Uu(e.stateNode, n, 2), e = lr(e, n, 2), e !== null && (Br(e, 2), Ft(e));
  }
  function je(e, n, t) {
    if (e.tag === 3) Sp(e, e, t);
    else for (; n !== null; ) {
      if (n.tag === 3) {
        Sp(n, e, t);
        break;
      } else if (n.tag === 1) {
        var r = n.stateNode;
        if (typeof n.type.getDerivedStateFromError == "function" || typeof r.componentDidCatch == "function" && (vr === null || !vr.has(r))) {
          e = Xn(t, e), t = kf(2), r = lr(n, t, 2), r !== null && (wf(t, r, n, e), Br(r, 2), Ft(r));
          break;
        }
      }
      n = n.return;
    }
  }
  function Fl(e, n, t) {
    var r = e.pingCache;
    if (r === null) {
      r = e.pingCache = new Dg();
      var o = /* @__PURE__ */ new Set();
      r.set(n, o);
    } else o = r.get(n), o === void 0 && (o = /* @__PURE__ */ new Set(), r.set(n, o));
    o.has(t) || (gl = !0, o.add(t), e = jg.bind(null, e, n, t), n.then(e, e));
  }
  function jg(e, n, t) {
    var r = e.pingCache;
    r !== null && r.delete(n), e.pingedLanes |= e.suspendedLanes & t, e.warmLanes &= ~t, $e === e && (Ce & t) === t && ((Je === 4 || Je === 3 && (Ce & 62914560) === Ce && 300 > wn() - Zs) && (Be & 2) === 0 ? Ho(e, 0) : vl |= t, Ro === Ce && (Ro = 0)), Ft(e);
  }
  function Cp(e, n) {
    n === 0 && (n = po()), e = jr(e, n), e !== null && (Br(e, n), Ft(e));
  }
  function Tg(e) {
    var n = e.memoizedState, t = 0;
    n !== null && (t = n.retryLane), Cp(e, t);
  }
  function Lg(e, n) {
    var t = 0;
    switch (e.tag) {
      case 31:
      case 13:
        var r = e.stateNode, o = e.memoizedState;
        o !== null && (t = o.retryLane);
        break;
      case 19:
        r = e.stateNode;
        break;
      case 22:
        r = e.stateNode._retryCache;
        break;
      default:
        throw Error(u(314));
    }
    r !== null && r.delete(n), Cp(e, t);
  }
  function Ig(e, n) {
    return Yt(e, n);
  }
  var Wo = null, Go = null, Dl = !1, ii = !1, Nl = !1, br = 0;
  function Ft(e) {
    e !== Go && e.next === null && (Go === null ? Wo = Go = e : Go = Go.next = e), ii = !0, Dl || (Dl = !0, $g());
  }
  function Ta(e, n) {
    if (!Nl && ii) {
      Nl = !0;
      do
        for (var t = !1, r = Wo; r !== null; ) {
          if (e !== 0) {
            var o = r.pendingLanes;
            if (o === 0) var a = 0;
            else {
              var i = r.suspendedLanes, c = r.pingedLanes;
              a = (1 << 31 - Sn(42 | e) + 1) - 1, a &= o & ~(i & ~c), a = a & 201326741 ? a & 201326741 | 1 : a ? a | 2 : 0;
            }
            a !== 0 && (t = !0, Np(r, a));
          } else a = Ce, a = fo(r, r === $e ? a : 0, r.cancelPendingCommit !== null || r.timeoutHandle !== -1), (a & 3) === 0 || Ar(r, a) || (t = !0, Np(r, a));
          r = r.next;
        }
      while (t);
      Nl = !1;
    }
  }
  function Rg() {
    xp();
  }
  function xp() {
    ii = Dl = !1;
    var e = 0;
    br !== 0 && Jg() && (e = br);
    for (var n = wn(), t = null, r = Wo; r !== null; ) {
      var o = r.next, a = Fp(r, n);
      a === 0 ? (r.next = null, t === null ? Wo = o : t.next = o, o === null && (Go = t)) : (t = r, (e !== 0 || (a & 3) !== 0) && (ii = !0)), r = o;
    }
    Qe !== 0 && Qe !== 5 || Ta(e), br !== 0 && (br = 0);
  }
  function Fp(e, n) {
    for (var t = e.suspendedLanes, r = e.pingedLanes, o = e.expirationTimes, a = e.pendingLanes & -62914561; 0 < a; ) {
      var i = 31 - Sn(a), c = 1 << i, p = o[i];
      p === -1 ? ((c & t) === 0 || (c & r) !== 0) && (o[i] = ra(c, n)) : p <= n && (e.expiredLanes |= c), a &= ~c;
    }
    if (n = $e, t = Ce, t = fo(e, e === n ? t : 0, e.cancelPendingCommit !== null || e.timeoutHandle !== -1), r = e.callbackNode, t === 0 || e === n && (Oe === 2 || Oe === 9) || e.cancelPendingCommit !== null) return r !== null && r !== null && Xt(r), e.callbackNode = null, e.callbackPriority = 0;
    if ((t & 3) === 0 || Ar(e, t)) {
      if (n = t & -t, n === e.callbackPriority) return n;
      switch (r !== null && Xt(r), ho(t)) {
        case 2:
        case 8:
          t = Dr;
          break;
        case 32:
          t = io;
          break;
        case 268435456:
          t = Gn;
          break;
        default:
          t = io;
      }
      return r = Dp.bind(null, e), t = Yt(t, r), e.callbackPriority = n, e.callbackNode = t, n;
    }
    return r !== null && r !== null && Xt(r), e.callbackPriority = 2, e.callbackNode = null, 2;
  }
  function Dp(e, n) {
    if (Qe !== 0 && Qe !== 5) return e.callbackNode = null, e.callbackPriority = 0, null;
    var t = e.callbackNode;
    if (si() && e.callbackNode !== t) return null;
    var r = Ce;
    return r = fo(e, e === $e ? r : 0, e.cancelPendingCommit !== null || e.timeoutHandle !== -1), r === 0 ? null : (pp(e, r, n), Fp(e, wn()), e.callbackNode != null && e.callbackNode === t ? Dp.bind(null, e) : null);
  }
  function Np(e, n) {
    if (si()) return null;
    pp(e, n, !0);
  }
  function $g() {
    ev(function() {
      (Be & 6) !== 0 ? Yt(Xa, Rg) : xp();
    });
  }
  function Al() {
    if (br === 0) {
      var e = Ur;
      e === 0 && (e = uo, uo <<= 1, (uo & 261888) === 0 && (uo = 256)), br = e;
    }
    return br;
  }
  function Ap(e) {
    return e == null || typeof e == "symbol" || typeof e == "boolean" ? null : typeof e == "function" ? e : os(e);
  }
  function Ug(e, n, t, r, o) {
    if (n === "submit" && t && t.stateNode === o) {
      var a = Ap((o[pn] || null).action), i = r.submitter;
      i && (n = (n = i[pn] || null) ? Ap(n.formAction) : i.getAttribute("formAction"), n !== null && (a = n, i = null));
      var c = new us("action", "action", null, r, o);
      e.push({ event: c, listeners: [{ instance: null, listener: function() {
        if (r.defaultPrevented) {
          if (br !== 0) {
            var p = new FormData(o, i);
            Tu(t, { pending: !0, data: p, method: o.method, action: a }, null, p);
          }
        } else typeof a == "function" && (c.preventDefault(), p = new FormData(o, i), Tu(t, { pending: !0, data: p, method: o.method, action: a }, a, p));
      }, currentTarget: o }] });
    }
  }
  for (var Bl = 0; Bl < nu.length; Bl++) {
    var Pl = nu[Bl], qg = Pl.toLowerCase(), Vg = Pl[0].toUpperCase() + Pl.slice(1);
    ut(qg, "on" + Vg);
  }
  ut(nd, "onAnimationEnd"), ut(td, "onAnimationIteration"), ut(rd, "onAnimationStart"), ut("dblclick", "onDoubleClick"), ut("focusin", "onFocus"), ut("focusout", "onBlur"), ut(Zh, "onTransitionRun"), ut(eg, "onTransitionStart"), ut(ng, "onTransitionCancel"), ut(od, "onTransitionEnd"), go("onMouseEnter", ["mouseout", "mouseover"]), go("onMouseLeave", ["mouseout", "mouseover"]), go("onPointerEnter", ["pointerout", "pointerover"]), go("onPointerLeave", ["pointerout", "pointerover"]), zr("onChange", "change click focusin focusout input keydown keyup selectionchange".split(" ")), zr("onSelect", "focusout contextmenu dragend focusin keydown keyup mousedown mouseup selectionchange".split(" ")), zr("onBeforeInput", ["compositionend", "keypress", "textInput", "paste"]), zr("onCompositionEnd", "compositionend focusout keydown keypress keyup mousedown".split(" ")), zr("onCompositionStart", "compositionstart focusout keydown keypress keyup mousedown".split(" ")), zr("onCompositionUpdate", "compositionupdate focusout keydown keypress keyup mousedown".split(" "));
  var La = "abort canplay canplaythrough durationchange emptied encrypted ended error loadeddata loadedmetadata loadstart pause play playing progress ratechange resize seeked seeking stalled suspend timeupdate volumechange waiting".split(" "), Hg = new Set("beforetoggle cancel close invalid load scroll scrollend toggle".split(" ").concat(La));
  function Bp(e, n) {
    n = (n & 4) !== 0;
    for (var t = 0; t < e.length; t++) {
      var r = e[t], o = r.event;
      r = r.listeners;
      e: {
        var a = void 0;
        if (n) for (var i = r.length - 1; 0 <= i; i--) {
          var c = r[i], p = c.instance, k = c.currentTarget;
          if (c = c.listener, p !== a && o.isPropagationStopped()) break e;
          a = c, o.currentTarget = k;
          try {
            a(o);
          } catch (x) {
            ds(x);
          }
          o.currentTarget = null, a = p;
        }
        else for (i = 0; i < r.length; i++) {
          if (c = r[i], p = c.instance, k = c.currentTarget, c = c.listener, p !== a && o.isPropagationStopped()) break e;
          a = c, o.currentTarget = k;
          try {
            a(o);
          } catch (x) {
            ds(x);
          }
          o.currentTarget = null, a = p;
        }
      }
    }
  }
  function Ee(e, n) {
    var t = n[w];
    t === void 0 && (t = n[w] = /* @__PURE__ */ new Set());
    var r = e + "__bubble";
    t.has(r) || (Pp(n, e, 2, !1), t.add(r));
  }
  function zl(e, n, t) {
    var r = 0;
    n && (r |= 4), Pp(t, e, r, n);
  }
  var ui = "_reactListening" + Math.random().toString(36).slice(2);
  function Ml(e) {
    if (!e[ui]) {
      e[ui] = !0, yc.forEach(function(t) {
        t !== "selectionchange" && (Hg.has(t) || zl(t, !1, e), zl(t, !0, e));
      });
      var n = e.nodeType === 9 ? e : e.ownerDocument;
      n === null || n[ui] || (n[ui] = !0, zl("selectionchange", !1, n));
    }
  }
  function Pp(e, n, t, r) {
    switch (wm(n)) {
      case 2:
        var o = Tv;
        break;
      case 8:
        o = Lv;
        break;
      default:
        o = ec;
    }
    t = o.bind(null, n, t, e), o = void 0, !$i || n !== "touchstart" && n !== "touchmove" && n !== "wheel" || (o = !0), r ? o !== void 0 ? e.addEventListener(n, t, { capture: !0, passive: o }) : e.addEventListener(n, t, !0) : o !== void 0 ? e.addEventListener(n, t, { passive: o }) : e.addEventListener(n, t, !1);
  }
  function Ol(e, n, t, r, o) {
    var a = r;
    if ((n & 1) === 0 && (n & 2) === 0 && r !== null) e: for (; ; ) {
      if (r === null) return;
      var i = r.tag;
      if (i === 3 || i === 4) {
        var c = r.stateNode.containerInfo;
        if (c === o) break;
        if (i === 4) for (i = r.return; i !== null; ) {
          var p = i.tag;
          if ((p === 3 || p === 4) && i.stateNode.containerInfo === o) return;
          i = i.return;
        }
        for (; c !== null; ) {
          if (i = de(c), i === null) return;
          if (p = i.tag, p === 5 || p === 6 || p === 26 || p === 27) {
            r = a = i;
            continue e;
          }
          c = c.parentNode;
        }
      }
      r = r.return;
    }
    Bc(function() {
      var k = a, x = Ii(t), A = [];
      e: {
        var v = ad.get(e);
        if (v !== void 0) {
          var S = us, L = e;
          switch (e) {
            case "keypress":
              if (ss(t) === 0) break e;
            case "keydown":
            case "keyup":
              S = Nh;
              break;
            case "focusin":
              L = "focus", S = Hi;
              break;
            case "focusout":
              L = "blur", S = Hi;
              break;
            case "beforeblur":
            case "afterblur":
              S = Hi;
              break;
            case "click":
              if (t.button === 2) break e;
            case "auxclick":
            case "dblclick":
            case "mousedown":
            case "mousemove":
            case "mouseup":
            case "mouseout":
            case "mouseover":
            case "contextmenu":
              S = Mc;
              break;
            case "drag":
            case "dragend":
            case "dragenter":
            case "dragexit":
            case "dragleave":
            case "dragover":
            case "dragstart":
            case "drop":
              S = vh;
              break;
            case "touchcancel":
            case "touchend":
            case "touchmove":
            case "touchstart":
              S = Mh;
              break;
            case nd:
            case td:
            case rd:
              S = kh;
              break;
            case od:
              S = jh;
              break;
            case "scroll":
            case "scrollend":
              S = hh;
              break;
            case "wheel":
              S = Lh;
              break;
            case "copy":
            case "cut":
            case "paste":
              S = Eh;
              break;
            case "gotpointercapture":
            case "lostpointercapture":
            case "pointercancel":
            case "pointerdown":
            case "pointermove":
            case "pointerout":
            case "pointerover":
            case "pointerup":
              S = jc;
              break;
            case "submit":
              S = Ph;
              break;
            case "toggle":
            case "beforetoggle":
              S = Rh;
          }
          var G = (n & 4) !== 0, me = !G && (e === "scroll" || e === "scrollend"), b = G ? v !== null ? v + "Capture" : null : v;
          G = [];
          for (var h = k, _; h !== null; ) {
            var N = h;
            if (_ = N.stateNode, N = N.tag, N !== 5 && N !== 26 && N !== 27 || _ === null || b === null || (N = sa(h, b), N != null && G.push(Ia(h, N, _))), me) break;
            h = h.return;
          }
          0 < G.length && (v = new S(v, L, null, t, x), A.push({ event: v, listeners: G }));
        }
      }
      if ((n & 7) === 0) {
        e: {
          if (S = e === "mouseover" || e === "pointerover", v = e === "mouseout" || e === "pointerout", S && t !== Li && (L = t.relatedTarget || t.fromElement) && (de(L) || L[Bt])) break e;
          (v || S) && (L = x.window === x ? x : (S = x.ownerDocument) ? S.defaultView || S.parentWindow : window, v ? (S = t.relatedTarget || t.toElement, v = k, S = S ? de(S) : null, S !== null && (me = m(S), G = S.tag, S !== me || G !== 5 && G !== 27 && G !== 6) && (S = null)) : (v = null, S = k), v !== S && (G = Mc, N = "onMouseLeave", b = "onMouseEnter", h = "mouse", (e === "pointerout" || e === "pointerover") && (G = jc, N = "onPointerLeave", b = "onPointerEnter", h = "pointer"), me = v == null ? L : Pr(v), _ = S == null ? L : Pr(S), L = new G(N, h + "leave", v, t, x), L.target = me, L.relatedTarget = _, N = null, de(x) === k && (G = new G(b, h + "enter", S, t, x), G.target = _, G.relatedTarget = me, N = G), me = N, G = v && S ? le(v, S, Kg) : null, v !== null && zp(A, L, v, G, !1), S !== null && me !== null && zp(A, me, S, G, !0)));
        }
        e: {
          if (v = k ? Pr(k) : window, S = v.nodeName && v.nodeName.toLowerCase(), S === "select" || S === "input" && v.type === "file") var q = Vc;
          else if (Uc(v)) if (Hc) q = Yh;
          else {
            q = Gh;
            var xe = Wh;
          }
          else S = v.nodeName, !S || S.toLowerCase() !== "input" || v.type !== "checkbox" && v.type !== "radio" ? k && Ti(k.elementType) && (q = Vc) : q = Qh;
          if (q && (q = q(e, k))) {
            qc(A, q, t, x);
            break e;
          }
          xe && xe(e, v, k);
        }
        switch (xe = k ? Pr(k) : window, e) {
          case "focusin":
            (Uc(xe) || xe.contentEditable === "true") && (Eo = xe, Ji = k, ma = null);
            break;
          case "focusout":
            ma = Ji = Eo = null;
            break;
          case "mousedown":
            Zi = !0;
            break;
          case "contextmenu":
          case "mouseup":
          case "dragend":
            Zi = !1, Zc(A, t, x);
            break;
          case "selectionchange":
            if (Jh) break;
          case "keydown":
          case "keyup":
            Zc(A, t, x);
        }
        var X;
        if (Wi) e: {
          switch (e) {
            case "compositionstart":
              var re = "onCompositionStart";
              break e;
            case "compositionend":
              re = "onCompositionEnd";
              break e;
            case "compositionupdate":
              re = "onCompositionUpdate";
              break e;
          }
          re = void 0;
        }
        else wo ? Rc(e, t) && (re = "onCompositionEnd") : e === "keydown" && t.keyCode === 229 && (re = "onCompositionStart");
        re && (Tc && t.locale !== "ko" && (wo || re !== "onCompositionStart" ? re === "onCompositionEnd" && wo && (X = Pc()) : (er = x, Ui = "value" in er ? er.value : er.textContent, wo = !0)), xe = li(k, re), 0 < xe.length && (re = new Oc(re, e, null, t, x), A.push({ event: re, listeners: xe }), X ? re.data = X : (X = $c(t), X !== null && (re.data = X)))), (X = Uh ? qh(e, t) : Vh(e, t)) && (re = li(k, "onBeforeInput"), 0 < re.length && (xe = new Oc("onBeforeInput", "beforeinput", null, t, x), A.push({ event: xe, listeners: re }), xe.data = X)), Ug(A, e, k, t, x);
      }
      Bp(A, n);
    });
  }
  function Ia(e, n, t) {
    return { instance: e, listener: n, currentTarget: t };
  }
  function li(e, n) {
    for (var t = n + "Capture", r = []; e !== null; ) {
      var o = e, a = o.stateNode;
      if (o = o.tag, o !== 5 && o !== 26 && o !== 27 || a === null || (o = sa(e, t), o != null && r.unshift(Ia(e, o, a)), o = sa(e, n), o != null && r.push(Ia(e, o, a))), e.tag === 3) return r;
      e = e.return;
    }
    return [];
  }
  function Kg(e) {
    if (e === null) return null;
    do
      e = e.return;
    while (e && e.tag !== 5 && e.tag !== 27);
    return e || null;
  }
  function zp(e, n, t, r, o) {
    for (var a = n._reactName, i = []; t !== null && t !== r; ) {
      var c = t, p = c.alternate, k = c.stateNode;
      if (c = c.tag, p !== null && p === r) break;
      c !== 5 && c !== 26 && c !== 27 || k === null || (p = k, o ? (k = sa(t, a), k != null && i.unshift(Ia(t, k, p))) : o || (k = sa(t, a), k != null && i.push(Ia(t, k, p)))), t = t.return;
    }
    i.length !== 0 && e.push({ event: n, listeners: i });
  }
  var Wg = /\r\n?/g, Gg = /\u0000|\uFFFD/g;
  function Mp(e) {
    return (typeof e == "string" ? e : "" + e).replace(Wg, `
`).replace(Gg, "");
  }
  function Op(e, n) {
    return n = Mp(n), Mp(e) === n;
  }
  function Te(e, n, t, r, o, a) {
    switch (t) {
      case "children":
        if (typeof r == "string") n === "body" || n === "textarea" && r === "" || yo(e, r);
        else if (typeof r == "number" || typeof r == "bigint") n !== "body" && yo(e, "" + r);
        else return;
        break;
      case "className":
        rs(e, "class", r);
        break;
      case "tabIndex":
        rs(e, "tabindex", r);
        break;
      case "dir":
      case "role":
      case "viewBox":
      case "width":
      case "height":
        rs(e, t, r);
        break;
      case "style":
        Nc(e, r, a);
        return;
      case "data":
        if (n !== "object") {
          rs(e, "data", r);
          break;
        }
      case "src":
      case "href":
        if (r === "" && (n !== "a" || t !== "href")) {
          e.removeAttribute(t);
          break;
        }
        if (r == null || typeof r == "function" || typeof r == "symbol" || typeof r == "boolean") {
          e.removeAttribute(t);
          break;
        }
        r = os(r), e.setAttribute(t, r);
        break;
      case "action":
      case "formAction":
        if (typeof r == "function") {
          e.setAttribute(t, "javascript:throw new Error('A React form was unexpectedly submitted. If you called form.submit() manually, consider using form.requestSubmit() instead. If you\\'re trying to use event.stopPropagation() in a submit event handler, consider also calling event.preventDefault().')");
          break;
        } else typeof a == "function" && (t === "formAction" ? (n !== "input" && Te(e, n, "name", o.name, o, null), Te(e, n, "formEncType", o.formEncType, o, null), Te(e, n, "formMethod", o.formMethod, o, null), Te(e, n, "formTarget", o.formTarget, o, null)) : (Te(e, n, "encType", o.encType, o, null), Te(e, n, "method", o.method, o, null), Te(e, n, "target", o.target, o, null)));
        if (r == null || typeof r == "symbol" || typeof r == "boolean") {
          e.removeAttribute(t);
          break;
        }
        r = os(r), e.setAttribute(t, r);
        break;
      case "onClick":
        r != null && (e.onclick = vt);
        return;
      case "onScroll":
        r != null && Ee("scroll", e);
        return;
      case "onScrollEnd":
        r != null && Ee("scrollend", e);
        return;
      case "dangerouslySetInnerHTML":
        if (r != null) {
          if (typeof r != "object" || !("__html" in r)) throw Error(u(61));
          if (t = r.__html, t != null) {
            if (o.children != null) throw Error(u(60));
            (a == null ? void 0 : a.__html) !== t && (e.innerHTML = t);
          }
        }
        break;
      case "multiple":
        e.multiple = r && typeof r != "function" && typeof r != "symbol";
        break;
      case "muted":
        e.muted = r && typeof r != "function" && typeof r != "symbol";
        break;
      case "suppressContentEditableWarning":
      case "suppressHydrationWarning":
      case "defaultValue":
      case "defaultChecked":
      case "innerHTML":
      case "ref":
        break;
      case "autoFocus":
        break;
      case "xlinkHref":
        if (r == null || typeof r == "function" || typeof r == "boolean" || typeof r == "symbol") {
          e.removeAttribute("xlink:href");
          break;
        }
        t = os(r), e.setAttributeNS("http://www.w3.org/1999/xlink", "xlink:href", t);
        break;
      case "contentEditable":
      case "spellCheck":
      case "draggable":
      case "value":
      case "autoReverse":
      case "externalResourcesRequired":
      case "focusable":
      case "preserveAlpha":
        r != null && typeof r != "function" && typeof r != "symbol" ? e.setAttribute(t, r) : e.removeAttribute(t);
        break;
      case "inert":
      case "allowFullScreen":
      case "async":
      case "autoPlay":
      case "controls":
      case "credentialless":
      case "default":
      case "defer":
      case "disabled":
      case "disablePictureInPicture":
      case "disableRemotePlayback":
      case "formNoValidate":
      case "hidden":
      case "loop":
      case "noModule":
      case "noValidate":
      case "open":
      case "playsInline":
      case "readOnly":
      case "required":
      case "reversed":
      case "scoped":
      case "seamless":
      case "itemScope":
        r && typeof r != "function" && typeof r != "symbol" ? e.setAttribute(t, "") : e.removeAttribute(t);
        break;
      case "capture":
      case "download":
        r === !0 ? e.setAttribute(t, "") : r !== !1 && r != null && typeof r != "function" && typeof r != "symbol" ? e.setAttribute(t, r) : e.removeAttribute(t);
        break;
      case "cols":
      case "rows":
      case "size":
      case "span":
        r != null && typeof r != "function" && typeof r != "symbol" && !isNaN(r) && 1 <= r ? e.setAttribute(t, r) : e.removeAttribute(t);
        break;
      case "rowSpan":
      case "start":
        r == null || typeof r == "function" || typeof r == "symbol" || isNaN(r) ? e.removeAttribute(t) : e.setAttribute(t, r);
        break;
      case "popover":
        Ee("beforetoggle", e), Ee("toggle", e), ts(e, "popover", r);
        break;
      case "xlinkActuate":
        Pt(e, "http://www.w3.org/1999/xlink", "xlink:actuate", r);
        break;
      case "xlinkArcrole":
        Pt(e, "http://www.w3.org/1999/xlink", "xlink:arcrole", r);
        break;
      case "xlinkRole":
        Pt(e, "http://www.w3.org/1999/xlink", "xlink:role", r);
        break;
      case "xlinkShow":
        Pt(e, "http://www.w3.org/1999/xlink", "xlink:show", r);
        break;
      case "xlinkTitle":
        Pt(e, "http://www.w3.org/1999/xlink", "xlink:title", r);
        break;
      case "xlinkType":
        Pt(e, "http://www.w3.org/1999/xlink", "xlink:type", r);
        break;
      case "xmlBase":
        Pt(e, "http://www.w3.org/XML/1998/namespace", "xml:base", r);
        break;
      case "xmlLang":
        Pt(e, "http://www.w3.org/XML/1998/namespace", "xml:lang", r);
        break;
      case "xmlSpace":
        Pt(e, "http://www.w3.org/XML/1998/namespace", "xml:space", r);
        break;
      case "is":
        ts(e, "is", r);
        break;
      case "innerText":
      case "textContent":
        return;
      default:
        if (!(2 < t.length) || t[0] !== "o" && t[0] !== "O" || t[1] !== "n" && t[1] !== "N") t = ph.get(t) || t, ts(e, t, r);
        else return;
    }
    Ae = !0;
  }
  function jl(e, n, t, r, o, a) {
    switch (t) {
      case "style":
        Nc(e, r, a);
        return;
      case "dangerouslySetInnerHTML":
        if (r != null) {
          if (typeof r != "object" || !("__html" in r)) throw Error(u(61));
          if (t = r.__html, t != null) {
            if (o.children != null) throw Error(u(60));
            (a == null ? void 0 : a.__html) !== t && (e.innerHTML = t);
          }
        }
        break;
      case "children":
        if (typeof r == "string") yo(e, r);
        else if (typeof r == "number" || typeof r == "bigint") yo(e, "" + r);
        else return;
        break;
      case "onScroll":
        r != null && Ee("scroll", e);
        return;
      case "onScrollEnd":
        r != null && Ee("scrollend", e);
        return;
      case "onClick":
        r != null && (e.onclick = vt);
        return;
      case "suppressContentEditableWarning":
      case "suppressHydrationWarning":
      case "innerHTML":
      case "ref":
        return;
      case "innerText":
      case "textContent":
        return;
      default:
        if (!bc.hasOwnProperty(t)) e: {
          if (t[0] === "o" && t[1] === "n" && (o = t.endsWith("Capture"), a = t.slice(2, o ? t.length - 7 : void 0), n = e[pn] || null, n = n != null ? n[t] : null, typeof n == "function" && e.removeEventListener(a, n, o), typeof r == "function")) {
            typeof n != "function" && n !== null && (t in e ? e[t] = null : e.hasAttribute(t) && e.removeAttribute(t)), e.addEventListener(a, r, o);
            break e;
          }
          Ae = !0, t in e ? e[t] = r : r === !0 ? e.setAttribute(t, "") : ts(e, t, r);
        }
        return;
    }
    Ae = !0;
  }
  function yn(e, n, t) {
    switch (n) {
      case "div":
      case "span":
      case "svg":
      case "path":
      case "a":
      case "g":
      case "p":
      case "li":
        break;
      case "img":
        Ee("error", e), Ee("load", e);
        var r = !1, o = !1, a;
        for (a in t) if (t.hasOwnProperty(a)) {
          var i = t[a];
          if (i != null) switch (a) {
            case "src":
              r = !0;
              break;
            case "srcSet":
              o = !0;
              break;
            case "children":
            case "dangerouslySetInnerHTML":
              throw Error(u(137, n));
            default:
              Te(e, n, a, i, t, null);
          }
        }
        o && Te(e, n, "srcSet", t.srcSet, t, null), r && Te(e, n, "src", t.src, t, null);
        return;
      case "input":
        Ee("invalid", e);
        var c = a = i = o = null, p = null, k = null;
        for (r in t) if (t.hasOwnProperty(r)) {
          var x = t[r];
          if (x != null) switch (r) {
            case "name":
              o = x;
              break;
            case "type":
              i = x;
              break;
            case "checked":
              p = x;
              break;
            case "defaultChecked":
              k = x;
              break;
            case "value":
              a = x;
              break;
            case "defaultValue":
              c = x;
              break;
            case "children":
            case "dangerouslySetInnerHTML":
              if (x != null) throw Error(u(137, n));
              break;
            default:
              Te(e, n, r, x, t, null);
          }
        }
        Cc(e, a, c, p, k, i, o, !1);
        return;
      case "select":
        Ee("invalid", e), r = i = a = null;
        for (o in t) if (t.hasOwnProperty(o) && (c = t[o], c != null)) switch (o) {
          case "value":
            a = c;
            break;
          case "defaultValue":
            i = c;
            break;
          case "multiple":
            r = c;
          default:
            Te(e, n, o, c, t, null);
        }
        n = a, t = i, e.multiple = !!r, n != null ? vo(e, !!r, n, !1) : t != null && vo(e, !!r, t, !0);
        return;
      case "textarea":
        Ee("invalid", e), a = o = r = null;
        for (i in t) if (t.hasOwnProperty(i) && (c = t[i], c != null)) switch (i) {
          case "value":
            r = c;
            break;
          case "defaultValue":
            o = c;
            break;
          case "children":
            a = c;
            break;
          case "dangerouslySetInnerHTML":
            if (c != null) throw Error(u(91));
            break;
          default:
            Te(e, n, i, c, t, null);
        }
        Fc(e, r, o, a);
        return;
      case "option":
        for (p in t) if (t.hasOwnProperty(p) && (r = t[p], r != null)) switch (p) {
          case "selected":
            e.selected = r && typeof r != "function" && typeof r != "symbol";
            break;
          default:
            Te(e, n, p, r, t, null);
        }
        return;
      case "dialog":
        Ee("beforetoggle", e), Ee("toggle", e), Ee("cancel", e), Ee("close", e);
        break;
      case "iframe":
      case "object":
        Ee("load", e);
        break;
      case "video":
      case "audio":
        for (r = 0; r < La.length; r++) Ee(La[r], e);
        break;
      case "image":
        Ee("error", e), Ee("load", e);
        break;
      case "details":
        Ee("toggle", e);
        break;
      case "embed":
      case "source":
      case "link":
        Ee("error", e), Ee("load", e);
      case "area":
      case "base":
      case "br":
      case "col":
      case "hr":
      case "keygen":
      case "meta":
      case "param":
      case "track":
      case "wbr":
      case "menuitem":
        for (k in t) if (t.hasOwnProperty(k) && (r = t[k], r != null)) switch (k) {
          case "children":
          case "dangerouslySetInnerHTML":
            throw Error(u(137, n));
          default:
            Te(e, n, k, r, t, null);
        }
        return;
      default:
        if (Ti(n)) {
          for (x in t) t.hasOwnProperty(x) && (r = t[x], r !== void 0 && jl(e, n, x, r, t, void 0));
          return;
        }
    }
    for (c in t) t.hasOwnProperty(c) && (r = t[c], r != null && Te(e, n, c, r, t, null));
  }
  var Qg = {};
  function Yg(e, n, t, r) {
    switch (n) {
      case "div":
      case "span":
      case "svg":
      case "path":
      case "a":
      case "g":
      case "p":
      case "li":
        break;
      case "input":
        var o = null, a = null, i = null, c = null, p = null, k = null, x = null;
        for (S in t) {
          var A = t[S];
          if (t.hasOwnProperty(S) && A != null) switch (S) {
            case "checked":
              break;
            case "value":
              break;
            case "defaultValue":
              p = A;
            default:
              r.hasOwnProperty(S) || Te(e, n, S, null, r, A);
          }
        }
        for (var v in r) {
          var S = r[v];
          if (A = t[v], r.hasOwnProperty(v) && (S != null || A != null)) switch (v) {
            case "type":
              S !== A && (Ae = !0), a = S;
              break;
            case "name":
              S !== A && (Ae = !0), o = S;
              break;
            case "checked":
              S !== A && (Ae = !0), k = S;
              break;
            case "defaultChecked":
              S !== A && (Ae = !0), x = S;
              break;
            case "value":
              S !== A && (Ae = !0), i = S;
              break;
            case "defaultValue":
              S !== A && (Ae = !0), c = S;
              break;
            case "children":
            case "dangerouslySetInnerHTML":
              if (S != null) throw Error(u(137, n));
              break;
            default:
              S !== A && Te(e, n, v, S, r, A);
          }
        }
        Oi(e, i, c, p, k, x, a, o);
        return;
      case "select":
        S = i = c = v = null;
        for (a in t) if (p = t[a], t.hasOwnProperty(a) && p != null) switch (a) {
          case "value":
            break;
          case "multiple":
            S = p;
          default:
            r.hasOwnProperty(a) || Te(e, n, a, null, r, p);
        }
        for (o in r) if (a = r[o], p = t[o], r.hasOwnProperty(o) && (a != null || p != null)) switch (o) {
          case "value":
            a !== p && (Ae = !0), v = a;
            break;
          case "defaultValue":
            a !== p && (Ae = !0), c = a;
            break;
          case "multiple":
            a !== p && (Ae = !0), i = a;
          default:
            a !== p && Te(e, n, o, a, r, p);
        }
        n = c, t = i, r = S, v != null ? vo(e, !!t, v, !1) : !!r != !!t && (n != null ? vo(e, !!t, n, !0) : vo(e, !!t, t ? [] : "", !1));
        return;
      case "textarea":
        S = v = null;
        for (c in t) if (o = t[c], t.hasOwnProperty(c) && o != null && !r.hasOwnProperty(c)) switch (c) {
          case "value":
            break;
          case "children":
            break;
          default:
            Te(e, n, c, null, r, o);
        }
        for (i in r) if (o = r[i], a = t[i], r.hasOwnProperty(i) && (o != null || a != null)) switch (i) {
          case "value":
            o !== a && (Ae = !0), v = o;
            break;
          case "defaultValue":
            o !== a && (Ae = !0), S = o;
            break;
          case "children":
            break;
          case "dangerouslySetInnerHTML":
            if (o != null) throw Error(u(91));
            break;
          default:
            o !== a && Te(e, n, i, o, r, a);
        }
        xc(e, v, S);
        return;
      case "option":
        for (var L in t) if (v = t[L], t.hasOwnProperty(L) && v != null && !r.hasOwnProperty(L)) switch (L) {
          case "selected":
            e.selected = !1;
            break;
          default:
            Te(e, n, L, null, r, v);
        }
        for (p in r) if (v = r[p], S = t[p], r.hasOwnProperty(p) && v !== S && (v != null || S != null)) switch (p) {
          case "selected":
            v !== S && (Ae = !0), e.selected = v && typeof v != "function" && typeof v != "symbol";
            break;
          default:
            Te(e, n, p, v, r, S);
        }
        return;
      case "img":
      case "link":
      case "area":
      case "base":
      case "br":
      case "col":
      case "embed":
      case "hr":
      case "keygen":
      case "meta":
      case "param":
      case "source":
      case "track":
      case "wbr":
      case "menuitem":
        for (var G in t) v = t[G], t.hasOwnProperty(G) && v != null && !r.hasOwnProperty(G) && Te(e, n, G, null, r, v);
        for (k in r) if (v = r[k], S = t[k], r.hasOwnProperty(k) && v !== S && (v != null || S != null)) switch (k) {
          case "children":
          case "dangerouslySetInnerHTML":
            if (v != null) throw Error(u(137, n));
            break;
          default:
            Te(e, n, k, v, r, S);
        }
        return;
      default:
        if (Ti(n)) {
          for (var me in t) v = t[me], t.hasOwnProperty(me) && v !== void 0 && !r.hasOwnProperty(me) && jl(e, n, me, void 0, r, v);
          for (x in r) v = r[x], S = t[x], !r.hasOwnProperty(x) || v === S || v === void 0 && S === void 0 || jl(e, n, x, v, r, S);
          return;
        }
    }
    for (var b in t) v = t[b], t.hasOwnProperty(b) && v != null && !r.hasOwnProperty(b) && Te(e, n, b, null, r, v);
    for (A in r) v = r[A], S = t[A], !r.hasOwnProperty(A) || v === S || v == null && S == null || Te(e, n, A, v, r, S);
  }
  function jp(e) {
    switch (e) {
      case "css":
      case "script":
      case "font":
      case "img":
      case "image":
      case "input":
      case "link":
        return !0;
      default:
        return !1;
    }
  }
  function Xg() {
    if (typeof performance.getEntriesByType == "function") {
      for (var e = 0, n = 0, t = performance.getEntriesByType("resource"), r = 0; r < t.length; r++) {
        var o = t[r], a = o.transferSize, i = o.initiatorType, c = o.duration;
        if (a && c && jp(i)) {
          for (i = 0, c = o.responseEnd, r += 1; r < t.length; r++) {
            var p = t[r], k = p.startTime;
            if (k > c) break;
            var x = p.transferSize, A = p.initiatorType;
            x && jp(A) && (p = p.responseEnd, i += x * (p < c ? 1 : (c - k) / (p - k)));
          }
          if (--r, n += 8 * (a + i) / (o.duration / 1e3), e++, 10 < e) break;
        }
      }
      if (0 < e) return n / e / 1e6;
    }
    return navigator.connection && (e = navigator.connection.downlink, typeof e == "number") ? e : 5;
  }
  var Tl = null, Ll = null;
  function Ra(e) {
    return e.nodeType === 9 ? e : e.ownerDocument;
  }
  function Tp(e) {
    switch (e) {
      case "http://www.w3.org/2000/svg":
        return 1;
      case "http://www.w3.org/1998/Math/MathML":
        return 2;
      default:
        return 0;
    }
  }
  function Lp(e, n) {
    if (e === 0) switch (n) {
      case "svg":
        return 1;
      case "math":
        return 2;
      default:
        return 0;
    }
    return e === 1 && n === "foreignObject" ? 0 : e;
  }
  function Ip(e, n, t, r) {
    return t = Ra(t).createElement(e), t[nn] = r, t[pn] = n, yn(t, e, n), ln(t), t;
  }
  function Il(e, n) {
    return e === "textarea" || e === "noscript" || typeof n.children == "string" || typeof n.children == "number" || typeof n.children == "bigint" || typeof n.dangerouslySetInnerHTML == "object" && n.dangerouslySetInnerHTML !== null && n.dangerouslySetInnerHTML.__html != null;
  }
  var Rl = null;
  function Jg() {
    var e = window.event;
    return e && e.type === "popstate" ? e === Rl ? !1 : (Rl = e, !0) : (Rl = null, !1);
  }
  var $l = typeof setTimeout == "function" ? setTimeout : void 0, Zg = typeof clearTimeout == "function" ? clearTimeout : void 0, Rp = typeof Promise == "function" ? Promise : void 0, $p = typeof requestAnimationFrame == "function" ? requestAnimationFrame : $l, ev = typeof queueMicrotask == "function" ? queueMicrotask : typeof Rp < "u" ? function(e) {
    return Rp.resolve(null).then(e).catch(nv);
  } : $l;
  function nv(e) {
    setTimeout(function() {
      throw e;
    });
  }
  function kr(e) {
    return e === "head";
  }
  function Up(e, n) {
    var t = n, r = 0;
    do {
      var o = t.nextSibling;
      if (e.removeChild(t), o && o.nodeType === 8) if (t = o.data, t === "/$" || t === "/&") {
        if (r === 0) {
          e.removeChild(o), na(n);
          return;
        }
        r--;
      } else if (t === "$" || t === "$?" || t === "$~" || t === "$!" || t === "&") r++;
      else if (t === "html") Ql(e.ownerDocument.documentElement);
      else if (t === "head") {
        t = e.ownerDocument.head, Ql(t);
        for (var a = t.firstChild; a; ) {
          var i = a.nextSibling, c = a.nodeName;
          a[te] || c === "SCRIPT" || c === "STYLE" || c === "LINK" && a.rel.toLowerCase() === "stylesheet" || t.removeChild(a), a = i;
        }
      } else t === "body" && Ql(e.ownerDocument.body);
      t = o;
    } while (t);
    na(n);
  }
  function qp(e, n) {
    var t = e;
    e = 0;
    do {
      var r = t.nextSibling;
      if (t.nodeType === 1 ? n ? (t._stashedDisplay = t.style.display, t.style.display = "none") : (t.style.display = t._stashedDisplay || "", t.getAttribute("style") === "" && t.removeAttribute("style")) : t.nodeType === 3 && (n ? (t._stashedText = t.nodeValue, t.nodeValue = "") : t.nodeValue = t._stashedText || ""), r && r.nodeType === 8) if (t = r.data, t === "/$") {
        if (e === 0) break;
        e--;
      } else t !== "$" && t !== "$?" && t !== "$~" && t !== "$!" || e++;
      t = r;
    } while (t);
  }
  function Vp(e, n, t) {
    if (n = CSS.escape(n) !== n ? "r-" + btoa(n).replace(/=/g, "") : n, e.style.viewTransitionName = n, t != null && (e.style.viewTransitionClass = t), t = getComputedStyle(e), t.display === "inline") {
      if (n = e.getClientRects(), n.length === 1) var r = 1;
      else for (var o = r = 0; o < n.length; o++) {
        var a = n[o];
        0 < a.width && 0 < a.height && r++;
      }
      r === 1 && (e = e.style, e.display = n.length === 1 ? "inline-block" : "block", e.marginTop = "-" + t.paddingTop, e.marginBottom = "-" + t.paddingBottom);
    }
  }
  function Hp(e, n) {
    e = e.style, n = n.style;
    var t = n != null ? n.hasOwnProperty("viewTransitionName") ? n.viewTransitionName : n.hasOwnProperty("view-transition-name") ? n["view-transition-name"] : null : null;
    e.viewTransitionName = t == null || typeof t == "boolean" ? "" : ("" + t).trim(), t = n != null ? n.hasOwnProperty("viewTransitionClass") ? n.viewTransitionClass : n.hasOwnProperty("view-transition-class") ? n["view-transition-class"] : null : null, e.viewTransitionClass = t == null || typeof t == "boolean" ? "" : ("" + t).trim(), e.display === "inline-block" && (n == null ? e.display = e.margin = "" : (t = n.display, e.display = t == null || typeof t == "boolean" ? "" : t, t = n.margin, t != null ? e.margin = t : (t = n.hasOwnProperty("marginTop") ? n.marginTop : n["margin-top"], e.marginTop = t == null || typeof t == "boolean" ? "" : t, n = n.hasOwnProperty("marginBottom") ? n.marginBottom : n["margin-bottom"], e.marginBottom = n == null || typeof n == "boolean" ? "" : n)));
  }
  function tv(e, n, t) {
    return t = t.ownerDocument.defaultView, { rect: e, abs: n.position === "absolute" || n.position === "fixed", clip: n.clipPath !== "none" || n.overflow !== "visible" || n.filter !== "none" || n.mask !== "none" || n.mask !== "none" || n.borderRadius !== "0px", view: 0 <= e.bottom && 0 <= e.right && e.top <= t.innerHeight && e.left <= t.innerWidth };
  }
  function Ul(e) {
    var n = e.getBoundingClientRect(), t = getComputedStyle(e);
    return tv(n, t, e);
  }
  function rv(e) {
    return e.documentElement.clientHeight;
  }
  function ov(e) {
    this.addEventListener("load", e), this.addEventListener("error", e);
  }
  function av(e, n, t, r, o, a, i, c, p) {
    var k = n.nodeType === 9 ? n : n.ownerDocument;
    try {
      var x = k.startViewTransition({ update: function() {
        var v = k.defaultView, S = v.navigation && v.navigation.transition, L = k.fonts.status;
        r();
        var G = [];
        if (L === "loaded" && (rv(k), k.fonts.status === "loading" && G.push(k.fonts.ready)), L = G.length, e !== null) for (var me = e.suspenseyImages, b = 0, h = 0; h < me.length; h++) {
          var _ = me[h];
          if (!_.complete) {
            var N = _.getBoundingClientRect();
            if (0 < N.bottom && 0 < N.right && N.top < v.innerHeight && N.left < v.innerWidth) {
              if (b += fm(_), b > fi) {
                G.length = L;
                break;
              }
              _ = new Promise(ov.bind(_)), G.push(_);
            }
          }
        }
        if (0 < G.length) return v = Promise.race([Promise.all(G), new Promise(function(q) {
          return setTimeout(q, 500);
        })]).then(o, o), (S ? Promise.allSettled([S.finished, v]) : v).then(a, a);
        if (o(), S) return S.finished.then(a, a);
        a();
      }, types: t });
      k.__reactViewTransition = x;
      var A = [];
      return x.ready.then(function() {
        for (var v = k.documentElement.getAnimations({ subtree: !0 }), S = 0; S < v.length; S++) {
          var L = v[S], G = L.effect, me = G.pseudoElement;
          if (me != null && me.startsWith("::view-transition")) {
            A.push(L), L = G.getKeyframes();
            for (var b = me = void 0, h = !0, _ = 0; _ < L.length; _++) {
              var N = L[_], q = N.width;
              if (me === void 0) me = q;
              else if (me !== q) {
                h = !1;
                break;
              }
              if (q = N.height, b === void 0) b = q;
              else if (b !== q) {
                h = !1;
                break;
              }
              delete N.width, delete N.height, N.transform === "none" && delete N.transform;
            }
            h && me !== void 0 && b !== void 0 && (G.setKeyframes(L), h = getComputedStyle(G.target, G.pseudoElement), h.width !== me || h.height !== b) && (h = L[0], h.width = me, h.height = b, h = L[L.length - 1], h.width = me, h.height = b, G.setKeyframes(L));
          }
        }
        i();
      }, function(v) {
        k.__reactViewTransition === x && (k.__reactViewTransition = null);
        try {
          if (typeof v == "object" && v !== null) switch (v.name) {
            case "InvalidStateError":
              (v.message === "View transition was skipped because document visibility state is hidden." || v.message === "Skipping view transition because document visibility state has become hidden." || v.message === "Skipping view transition because viewport size changed." || v.message === "Transition was aborted because of invalid state") && (v = null);
          }
          v !== null && p(v);
        } finally {
          r(), o(), i();
        }
      }), x.finished.finally(function() {
        for (var v = 0; v < A.length; v++) A[v].cancel();
        k.__reactViewTransition === x && (k.__reactViewTransition = null), c();
      }), x;
    } catch {
      return r(), o(), i(), null;
    }
  }
  function Zr(e, n) {
    this._scope = document.documentElement, this._selector = "::view-transition-" + e + "(" + n + ")";
  }
  Zr.prototype.animate = function(e, n) {
    return n = typeof n == "number" ? { duration: n } : M({}, n), n.pseudoElement = this._selector, this._scope.animate(e, n);
  }, Zr.prototype.getAnimations = function() {
    for (var e = this._scope, n = this._selector, t = e.getAnimations({ subtree: !0 }), r = [], o = 0; o < t.length; o++) {
      var a = t[o].effect;
      a !== null && a.target === e && a.pseudoElement === n && r.push(t[o]);
    }
    return r;
  }, Zr.prototype.getComputedStyle = function() {
    return getComputedStyle(this._scope, this._selector);
  };
  function Kp(e) {
    return { name: e, group: new Zr("group", e), imagePair: new Zr("image-pair", e), old: new Zr("old", e), new: new Zr("new", e) };
  }
  function Hn(e) {
    this._fragmentFiber = e, this._observers = this._eventListeners = null;
  }
  Hn.prototype.addEventListener = function(e, n, t) {
    var r = null, o = null;
    if (!(t != null && typeof t != "boolean" && (r = t.signal || null, r !== null && r.aborted))) {
      this._eventListeners === null && (this._eventListeners = []);
      var a = this._eventListeners;
      if (Gp(a, e, n, t) === -1) {
        var i = this, c = n;
        t != null && typeof t != "boolean" && t.once === !0 && (c = function(p) {
          i.removeEventListener(e, n, t), typeof n == "function" ? n.call(this, p) : n.handleEvent(p);
        }), r !== null && (o = i.removeEventListener.bind(i, e, n, t), r.addEventListener("abort", o, { once: !0 }), o = r.removeEventListener.bind(r, "abort", o)), r = Qo(t), a.push({ type: e, listener: n, optionsOrUseCapture: t, attachedListener: c, cleanup: o }), y(this._fragmentFiber.child, !1, sv, e, c, r);
      }
      this._eventListeners = a;
    }
  };
  function sv(e, n, t, r) {
    return V(e).addEventListener(n, t, r), !1;
  }
  Hn.prototype.removeEventListener = function(e, n, t) {
    var r = this._eventListeners;
    if (r !== null && (n = Gp(r, e, n, t), n !== -1)) {
      var o = r[n];
      t = o.attachedListener;
      var a = o.cleanup;
      o = Qo(o.optionsOrUseCapture), y(this._fragmentFiber.child, !1, iv, e, t, o), r.splice(n, 1), a !== null && a();
    }
  };
  function iv(e, n, t, r) {
    return V(e).removeEventListener(n, t, r), !1;
  }
  function Qo(e) {
    return e != null && typeof e != "boolean" && (e.once === !0 || e.signal instanceof AbortSignal) ? { capture: e.capture, passive: e.passive } : e;
  }
  function Wp(e) {
    return e == null ? "c=0" : typeof e == "boolean" ? "c=" + (e ? "1" : "0") : "c=" + (e.capture ? "1" : "0");
  }
  function Gp(e, n, t, r) {
    if (e.length === 0) return -1;
    r = Wp(r);
    for (var o = 0; o < e.length; o++) {
      var a = e[o];
      if (a.type === n && a.listener === t && Wp(a.optionsOrUseCapture) === r) return o;
    }
    return -1;
  }
  Hn.prototype.dispatchEvent = function(e) {
    var n = j(this._fragmentFiber);
    if (n === null) return !0;
    n = V(n);
    var t = this._eventListeners;
    if (t !== null && 0 < t.length || !e.bubbles) {
      var r = n.nodeType === 9 ? n.createComment("") : document.createTextNode("");
      if (t) for (var o = 0; o < t.length; o++) {
        var a = t[o];
        r.addEventListener(a.type, a.attachedListener, Qo(a.optionsOrUseCapture));
      }
      if (n.appendChild(r), e = r.dispatchEvent(e), t) for (o = 0; o < t.length; o++) a = t[o], r.removeEventListener(a.type, a.attachedListener, Qo(a.optionsOrUseCapture));
      return n.removeChild(r), e;
    }
    return n.dispatchEvent(e);
  }, Hn.prototype.focus = function(e) {
    y(this._fragmentFiber.child, !0, Qp, e, void 0, void 0);
  };
  function Qp(e, n) {
    return e.tag === 6 ? !1 : (e = V(e), bv(e, n));
  }
  Hn.prototype.focusLast = function(e) {
    var n = [];
    y(this._fragmentFiber.child, !0, ql, n, void 0, void 0);
    for (var t = n.length - 1; 0 <= t && !Qp(n[t], e); t--) ;
  };
  function ql(e, n) {
    return n.push(e), !1;
  }
  Hn.prototype.blur = function() {
    var e = j(this._fragmentFiber);
    e !== null && (e = V(e), e = Ra(e).activeElement, e !== null && y(this._fragmentFiber.child, !1, uv, e, void 0, void 0));
  };
  function uv(e, n) {
    return e.tag === 6 ? !1 : (e = V(e), e === n || e.contains(n) ? (n.blur(), !0) : !1);
  }
  Hn.prototype.observeUsing = function(e) {
    this._observers === null && (this._observers = /* @__PURE__ */ new Set()), this._observers.add(e), y(this._fragmentFiber.child, !1, lv, e, void 0, void 0);
  };
  function lv(e, n) {
    return e.tag === 6 || (e = V(e), n.observe(e)), !1;
  }
  Hn.prototype.unobserveUsing = function(e) {
    var n = this._observers;
    if (n !== null && n.has(e)) {
      n.delete(e), y(this._fragmentFiber.child, !1, cv, e, void 0, void 0);
      for (var t = n = 0; t < pt.length; t++) {
        var r = pt[t];
        r.fragmentInstance === this && r.observer === e ? e.unobserve(r.instance) : pt[n++] = r;
      }
      pt.length = n;
    }
  };
  function cv(e, n) {
    return e.tag === 6 || (e = V(e), n.unobserve(e)), !1;
  }
  var pt = [], Vl = !1;
  function dv(e, n, t) {
    pt.push({ fragmentInstance: e, observer: n, instance: t }), Vl || (Vl = !0, kv(function() {
      Vl = !1;
      var r = pt;
      pt = [];
      for (var o = 0; o < r.length; o++) {
        var a = r[o];
        a.observer.unobserve(a.instance);
      }
    }));
  }
  Hn.prototype.getClientRects = function() {
    var e = [];
    return y(this._fragmentFiber.child, !1, fv, e, void 0, void 0), e;
  };
  function fv(e, n) {
    if (e.tag === 6) {
      e = e.stateNode;
      var t = e.ownerDocument.createRange();
      t.selectNodeContents(e), n.push.apply(n, t.getClientRects());
    } else e = V(e), n.push.apply(n, e.getClientRects());
    return !1;
  }
  Hn.prototype.getRootNode = function(e) {
    var n = j(this._fragmentFiber);
    return n === null ? this : V(n).getRootNode(e);
  }, Hn.prototype.compareDocumentPosition = function(e) {
    var n = j(this._fragmentFiber);
    if (n === null) return Node.DOCUMENT_POSITION_DISCONNECTED;
    var t = [];
    y(this._fragmentFiber.child, !1, ql, t, void 0, void 0);
    var r = V(n);
    if (t.length === 0) {
      if (t = r, H(this._fragmentFiber)) {
        e: {
          for (n = this._fragmentFiber.return; n !== null; ) {
            if (n.tag === 4) {
              n = n.stateNode.containerInfo;
              break e;
            }
            if (n.tag === 3 || n.tag === 5 || n.tag === 27) break;
            n = n.return;
          }
          n = null;
        }
        n != null && (t = n);
      }
      n = this._fragmentFiber;
      var o = r = t.compareDocumentPosition(e);
      return t === e ? o = Node.DOCUMENT_POSITION_CONTAINS : r & Node.DOCUMENT_POSITION_CONTAINED_BY && (t = ae(n)[1], t === null ? o = Node.DOCUMENT_POSITION_PRECEDING : (e = V(t).compareDocumentPosition(e), o = e === 0 || e & Node.DOCUMENT_POSITION_FOLLOWING ? Node.DOCUMENT_POSITION_FOLLOWING : Node.DOCUMENT_POSITION_PRECEDING)), o |= Node.DOCUMENT_POSITION_IMPLEMENTATION_SPECIFIC;
    }
    n = V(t[0]), o = V(t[t.length - 1]);
    var a = H(this._fragmentFiber) ? n.parentElement : r;
    if (a == null) return Node.DOCUMENT_POSITION_DISCONNECTED;
    r = a.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_CONTAINED_BY, a = a.compareDocumentPosition(o) & Node.DOCUMENT_POSITION_CONTAINED_BY;
    var i = n.compareDocumentPosition(e), c = o.compareDocumentPosition(e), p = i & Node.DOCUMENT_POSITION_CONTAINED_BY || c & Node.DOCUMENT_POSITION_CONTAINED_BY;
    return c = r && a && i & Node.DOCUMENT_POSITION_FOLLOWING && c & Node.DOCUMENT_POSITION_PRECEDING, n = r && n === e || a && o === e || p || c ? Node.DOCUMENT_POSITION_CONTAINED_BY : !r && n === e || !a && o === e ? Node.DOCUMENT_POSITION_IMPLEMENTATION_SPECIFIC : i, n & Node.DOCUMENT_POSITION_DISCONNECTED || n & Node.DOCUMENT_POSITION_IMPLEMENTATION_SPECIFIC || pv(n, this._fragmentFiber, t[0], t[t.length - 1], e) ? n : Node.DOCUMENT_POSITION_IMPLEMENTATION_SPECIFIC;
  };
  function pv(e, n, t, r, o) {
    var a = de(o);
    if (e & Node.DOCUMENT_POSITION_CONTAINED_BY) {
      if (t = !!a) e: {
        for (; a !== null; ) {
          if (a.tag === 7 && (a === n || a.alternate === n)) {
            t = !0;
            break e;
          }
          a = a.return;
        }
        t = !1;
      }
      return t;
    }
    if (e & Node.DOCUMENT_POSITION_CONTAINS) {
      if (a === null) return a = o.ownerDocument, o === a || o === a.documentElement || o === a.body;
      e: {
        for (a = n, n = j(n); a !== null; ) {
          if (!(a.tag !== 5 && a.tag !== 3 && a.tag !== 27 || a !== n && a.alternate !== n)) {
            a = !0;
            break e;
          }
          a = a.return;
        }
        a = !1;
      }
      return a;
    }
    return e & Node.DOCUMENT_POSITION_PRECEDING ? ((n = !!a) && !(n = a === t) && (n = le(t, a, Z), n === null ? n = !1 : (y(n, !0, be, a, t), a = fe, fe = null, n = a !== null)), n) : e & Node.DOCUMENT_POSITION_FOLLOWING ? ((n = !!a) && !(n = a === r) && (n = le(r, a, Z), n === null ? n = !1 : (y(n, !0, Ue, a, r), a = fe, ke = fe = null, n = a !== null)), n) : !1;
  }
  function Yp(e, n) {
    var t = e.ownerDocument.createRange();
    t.selectNodeContents(e), e = t.getBoundingClientRect(), window.scrollTo(window.scrollX + e.left, n ? window.scrollY + e.top : window.scrollY + e.bottom - window.innerHeight);
  }
  Hn.prototype.scrollIntoView = function(e) {
    if (typeof e == "object") throw Error(u(566));
    var n = [];
    y(this._fragmentFiber.child, !1, ql, n, void 0, void 0);
    var t = e !== !1;
    if (n.length === 0) {
      var r = ae(this._fragmentFiber);
      if (r = t ? r[1] || r[0] || j(this._fragmentFiber) : r[0] || r[1], r === null) return;
      if (r.tag === 6) {
        e = V(r), Yp(e, t);
        return;
      }
      if (r = V(r), r.nodeType !== 9) {
        if (r.nodeType === 11) {
          t = "host" in r ? r.host : null, t !== null && t.scrollIntoView(e);
          return;
        }
        r.scrollIntoView(e);
      }
    }
    for (r = t ? n.length - 1 : 0; r !== (t ? -1 : n.length); ) {
      var o = n[r];
      o.tag === 6 ? (o = V(o), Yp(o, t)) : V(o).scrollIntoView(e), r += t ? -1 : 1;
    }
  };
  function mv(e, n) {
    return e = V(e), Xp(e, n), !1;
  }
  function Xp(e, n) {
    e.reactFragments == null && (e.reactFragments = /* @__PURE__ */ new Set()), e.reactFragments.add(n);
  }
  function Jp(e, n) {
    var t = n._eventListeners;
    if (t !== null) for (var r = 0; r < t.length; r++) {
      var o = t[r];
      e.addEventListener(o.type, o.attachedListener, Qo(o.optionsOrUseCapture));
    }
    e.nodeType !== 3 && (t = n._observers, t !== null && t.forEach(function(a) {
      for (var i = 0, c = 0; c < pt.length; c++) {
        var p = pt[c];
        (p.fragmentInstance !== n || p.observer !== a || p.instance !== e) && (pt[i++] = p);
      }
      pt.length = i, a.observe(e);
    }), Xp(e, n));
  }
  function hv(e, n) {
    var t = n._eventListeners;
    if (t !== null) for (var r = 0; r < t.length; r++) {
      var o = t[r];
      e.removeEventListener(o.type, o.attachedListener, Qo(o.optionsOrUseCapture));
    }
    e.nodeType !== 3 && (t = n._observers, t !== null && t.forEach(function(a) {
      typeof a.rootMargin == "string" ? dv(n, a, e) : a.unobserve(e);
    }), e.reactFragments != null && e.reactFragments.delete(n));
  }
  function Hl(e) {
    var n = e.firstChild;
    for (n && n.nodeType === 10 && (n = n.nextSibling); n; ) {
      var t = n;
      switch (n = n.nextSibling, t.nodeName) {
        case "HTML":
        case "HEAD":
        case "BODY":
          Hl(t), He(t);
          continue;
        case "SCRIPT":
        case "STYLE":
          continue;
        case "LINK":
          if (t.rel.toLowerCase() === "stylesheet") continue;
      }
      e.removeChild(t);
    }
  }
  function gv(e, n, t, r) {
    for (; e.nodeType === 1; ) {
      var o = t;
      if (e.nodeName.toLowerCase() !== n.toLowerCase()) {
        if (!r && (e.nodeName !== "INPUT" || e.type !== "hidden")) break;
      } else if (r) {
        if (!e[te]) switch (n) {
          case "meta":
            if (!e.hasAttribute("itemprop")) break;
            return e;
          case "link":
            if (a = e.getAttribute("rel"), a === "stylesheet" && e.hasAttribute("data-precedence") || a !== o.rel || e.getAttribute("href") !== (o.href == null || o.href === "" ? null : o.href) || e.getAttribute("crossorigin") !== (o.crossOrigin == null ? null : o.crossOrigin) || e.getAttribute("title") !== (o.title == null ? null : o.title)) break;
            return e;
          case "style":
            if (e.hasAttribute("data-precedence")) break;
            return e;
          case "script":
            if (a = e.getAttribute("src"), (a !== (o.src == null ? null : o.src) || e.getAttribute("type") !== (o.type == null ? null : o.type) || e.getAttribute("crossorigin") !== (o.crossOrigin == null ? null : o.crossOrigin)) && a && e.hasAttribute("async") && !e.hasAttribute("itemprop")) break;
            return e;
          default:
            return e;
        }
      } else if (n === "input" && e.type === "hidden") {
        var a = o.name == null ? null : "" + o.name;
        if (o.type === "hidden" && e.getAttribute("name") === a) return e;
      } else return e;
      if (e = tt(e.nextSibling), e === null) break;
    }
    return null;
  }
  function vv(e, n, t) {
    if (n === "") return null;
    for (; e.nodeType !== 3; ) if ((e.nodeType !== 1 || e.nodeName !== "INPUT" || e.type !== "hidden") && !t || (e = tt(e.nextSibling), e === null)) return null;
    return e;
  }
  function Zp(e, n) {
    for (; e.nodeType !== 8; ) if ((e.nodeType !== 1 || e.nodeName !== "INPUT" || e.type !== "hidden") && !n || (e = tt(e.nextSibling), e === null)) return null;
    return e;
  }
  function Kl(e) {
    return e.data === "$?" || e.data === "$~";
  }
  function Wl(e) {
    return e.data === "$!" || e.data === "$?" && e.ownerDocument.readyState !== "loading";
  }
  function yv(e, n) {
    var t = e.ownerDocument;
    if (e.data === "$~") e._reactRetry = n;
    else if (e.data !== "$?" || t.readyState !== "loading") n();
    else {
      var r = function() {
        n(), t.removeEventListener("DOMContentLoaded", r);
      };
      t.addEventListener("DOMContentLoaded", r), e._reactRetry = r;
    }
  }
  function tt(e) {
    for (; e != null; e = e.nextSibling) {
      var n = e.nodeType;
      if (n === 1 || n === 3) break;
      if (n === 8) {
        if (n = e.data, n === "$" || n === "$!" || n === "$?" || n === "$~" || n === "&" || n === "F!" || n === "F") break;
        if (n === "/$" || n === "/&") return null;
      }
    }
    return e;
  }
  var Gl = null;
  function em(e) {
    e = e.nextSibling;
    for (var n = 0; e; ) {
      if (e.nodeType === 8) {
        var t = e.data;
        if (t === "/$" || t === "/&") {
          if (n === 0) return tt(e.nextSibling);
          n--;
        } else t !== "$" && t !== "$!" && t !== "$?" && t !== "$~" && t !== "&" || n++;
      }
      e = e.nextSibling;
    }
    return null;
  }
  function nm(e) {
    e = e.previousSibling;
    for (var n = 0; e; ) {
      if (e.nodeType === 8) {
        var t = e.data;
        if (t === "$" || t === "$!" || t === "$?" || t === "$~" || t === "&") {
          if (n === 0) return e;
          n--;
        } else t !== "/$" && t !== "/&" || n++;
      }
      e = e.previousSibling;
    }
    return null;
  }
  function bv(e, n) {
    function t() {
      r = !0;
    }
    if (e.ownerDocument.activeElement === e) return !0;
    var r = !1;
    try {
      e.ownerDocument.addEventListener("focus", t, !0), (e.focus || HTMLElement.prototype.focus).call(e, n);
    } finally {
      e.ownerDocument.removeEventListener("focus", t, !0);
    }
    return r;
  }
  function kv(e) {
    $p(function() {
      $p(function(n) {
        return e(n);
      });
    });
  }
  function tm(e, n, t) {
    switch (n = Ra(t), e) {
      case "html":
        if (e = n.documentElement, !e) throw Error(u(452));
        return e;
      case "head":
        if (e = n.head, !e) throw Error(u(453));
        return e;
      case "body":
        if (e = n.body, !e) throw Error(u(454));
        return e;
      default:
        throw Error(u(451));
    }
  }
  function rm(e, n, t) {
    for (var r in t) {
      var o = t[r];
      t.hasOwnProperty(r) && o != null && Te(e, n, r, null, Qg, o);
    }
    t.dangerouslySetInnerHTML != null && (e.textContent = ""), e.onclick === vt && (e.onclick = null), He(e);
  }
  function Ql(e) {
    for (var n = e.attributes; n.length; ) e.removeAttributeNode(n[0]);
    He(e);
  }
  var rt = /* @__PURE__ */ new Map(), om = /* @__PURE__ */ new Set();
  function $a(e) {
    if (typeof e.getRootNode == "function") {
      var n = e.getRootNode();
      if (n.nodeType === 9 || n.nodeType === 11) return n;
    }
    return e.nodeType === 9 ? e : e.ownerDocument;
  }
  var Ht = se.d;
  se.d = { f: wv, r: Ev, D: _v, C: Sv, L: Cv, m: xv, X: Dv, S: Fv, M: Nv };
  function wv() {
    var e = Ht.f(), n = ri();
    return e || n;
  }
  function Ev(e) {
    var n = Ge(e);
    n !== null && n.tag === 5 && n.type === "form" ? af(n) : Ht.r(e);
  }
  var Yo = typeof document > "u" ? null : document;
  function am(e, n, t) {
    var r = Yo;
    if (r && typeof n == "string" && n) {
      var o = it(n);
      o = 'link[rel="' + e + '"][href="' + o + '"]', typeof t == "string" && (o += '[crossorigin="' + t + '"]'), om.has(o) || (om.add(o), e = { rel: e, crossOrigin: t, href: n }, r.querySelector(o) === null && (n = r.createElement("link"), yn(n, "link", e), ln(n), r.head.appendChild(n)));
    }
  }
  function _v(e) {
    Ht.D(e), am("dns-prefetch", e, null);
  }
  function Sv(e, n) {
    Ht.C(e, n), am("preconnect", e, n);
  }
  function Cv(e, n, t) {
    Ht.L(e, n, t);
    var r = Yo;
    if (r && e && n) {
      var o = 'link[rel="preload"][as="' + it(n) + '"]';
      n === "image" && t && t.imageSrcSet ? (o += '[imagesrcset="' + it(t.imageSrcSet) + '"]', typeof t.imageSizes == "string" && (o += '[imagesizes="' + it(t.imageSizes) + '"]')) : o += '[href="' + it(e) + '"]';
      var a = o;
      switch (n) {
        case "style":
          a = Xo(e);
          break;
        case "script":
          a = Jo(e);
      }
      if (!(rt.has(a) || (e = M({ rel: "preload", href: n === "image" && t && t.imageSrcSet ? void 0 : e, as: n }, t), rt.set(a, e), r.querySelector(o) !== null || n === "style" && r.querySelector(Ua(a)) || n === "script" && r.querySelector(qa(a))))) {
        var i = r.createElement("link");
        yn(i, "link", e), n === "style" && (i[he] = !0, i.onload = i.onerror = function() {
          vc(i);
        }), ln(i), r.head.appendChild(i);
      }
    }
  }
  function xv(e, n) {
    Ht.m(e, n);
    var t = Yo;
    if (t && e) {
      var r = n && typeof n.as == "string" ? n.as : "script", o = 'link[rel="modulepreload"][as="' + it(r) + '"][href="' + it(e) + '"]', a = o;
      switch (r) {
        case "audioworklet":
        case "paintworklet":
        case "serviceworker":
        case "sharedworker":
        case "worker":
        case "script":
          a = Jo(e);
      }
      if (!rt.has(a) && (e = M({ rel: "modulepreload", href: e }, n), rt.set(a, e), t.querySelector(o) === null)) {
        switch (r) {
          case "audioworklet":
          case "paintworklet":
          case "serviceworker":
          case "sharedworker":
          case "worker":
          case "script":
            if (t.querySelector(qa(a))) return;
        }
        r = t.createElement("link"), yn(r, "link", e), ln(r), t.head.appendChild(r);
      }
    }
  }
  function Fv(e, n, t) {
    Ht.S(e, n, t);
    var r = Yo;
    if (r && e) {
      var o = Zt(r).hoistableStyles, a = Xo(e);
      n = n || "default";
      var i = o.get(a);
      if (!i) {
        var c = { loading: 0, preload: null };
        if (i = r.querySelector(Ua(a))) c.loading = 5;
        else {
          e = M({ rel: "stylesheet", href: e, "data-precedence": n }, t), (t = rt.get(a)) && Yl(e, t);
          var p = i = r.createElement("link");
          ln(p), yn(p, "link", e), p._p = new Promise(function(k, x) {
            p.onload = k, p.onerror = x;
          }), p.addEventListener("load", function() {
            c.loading |= 1;
          }), p.addEventListener("error", function() {
            c.loading |= 2;
          }), c.loading |= 4, ci(i, n, r);
        }
        i = { type: "stylesheet", instance: i, count: 1, state: c }, o.set(a, i);
      }
    }
  }
  function Dv(e, n) {
    Ht.X(e, n);
    var t = Yo;
    if (t && e) {
      var r = Zt(t).hoistableScripts, o = Jo(e), a = r.get(o);
      a || (a = t.querySelector(qa(o)), a || (e = M({ src: e, async: !0 }, n), (n = rt.get(o)) && Xl(e, n), a = t.createElement("script"), ln(a), yn(a, "link", e), t.head.appendChild(a)), a = { type: "script", instance: a, count: 1, state: null }, r.set(o, a));
    }
  }
  function Nv(e, n) {
    Ht.M(e, n);
    var t = Yo;
    if (t && e) {
      var r = Zt(t).hoistableScripts, o = Jo(e), a = r.get(o);
      a || (a = t.querySelector(qa(o)), a || (e = M({ src: e, async: !0, type: "module" }, n), (n = rt.get(o)) && Xl(e, n), a = t.createElement("script"), ln(a), yn(a, "link", e), t.head.appendChild(a)), a = { type: "script", instance: a, count: 1, state: null }, r.set(o, a));
    }
  }
  function sm(e, n, t, r) {
    var o = (o = at.current) ? $a(o) : null;
    if (!o) throw Error(u(446));
    switch (e) {
      case "meta":
      case "title":
        return null;
      case "style":
        return typeof t.precedence == "string" && typeof t.href == "string" ? (t = Xo(t.href), n = Zt(o).hoistableStyles, r = n.get(t), r || (r = { type: "style", instance: null, count: 0, state: null }, n.set(t, r)), r) : { type: "void", instance: null, count: 0, state: null };
      case "link":
        if (t.rel === "stylesheet" && typeof t.href == "string" && typeof t.precedence == "string") {
          e = Xo(t.href);
          var a = Zt(o).hoistableStyles, i = a.get(e);
          if (i || (o = o.ownerDocument || o, i = { type: "stylesheet", instance: null, count: 0, state: { loading: 0, preload: null } }, a.set(e, i), (a = o.querySelector(Ua(e))) ? a._p || (i.instance = a, i.state.loading = 5) : (a = rt.get(e), a || (a = { rel: "preload", as: "style", href: t.href, crossOrigin: t.crossOrigin, integrity: t.integrity, media: t.media, hrefLang: t.hrefLang, referrerPolicy: t.referrerPolicy }, rt.set(e, a)), Av(o, e, a, i.state))), n && r === null) throw Error(u(528, ""));
          return i;
        }
        if (n && r !== null) throw Error(u(529, ""));
        return null;
      case "script":
        return n = t.async, t = t.src, typeof t == "string" && n && typeof n != "function" && typeof n != "symbol" ? (t = Jo(t), n = Zt(o).hoistableScripts, r = n.get(t), r || (r = { type: "script", instance: null, count: 0, state: null }, n.set(t, r)), r) : { type: "void", instance: null, count: 0, state: null };
      default:
        throw Error(u(444, e));
    }
  }
  function Xo(e) {
    return 'href="' + it(e) + '"';
  }
  function Ua(e) {
    return 'link[rel="stylesheet"][' + e + "]";
  }
  function im(e) {
    return M({}, e, { "data-precedence": e.precedence, precedence: null });
  }
  function Av(e, n, t, r) {
    if (n = e.querySelector('link[rel="preload"][as="style"][' + n + "]")) {
      if (n[he] !== !0) {
        r.loading = 1;
        return;
      }
    } else n = e.createElement("link"), n[he] = !0, n.onload = n.onerror = vc.bind(null, n), yn(n, "link", t), ln(n), e.head.appendChild(n);
    r.preload = n, n.addEventListener("load", function() {
      return r.loading |= 1;
    }), n.addEventListener("error", function() {
      return r.loading |= 2;
    });
  }
  function Jo(e) {
    return '[src="' + it(e) + '"]';
  }
  function qa(e) {
    return "script[async]" + e;
  }
  function um(e, n, t) {
    if (n.count++, n.instance === null) switch (n.type) {
      case "style":
        var r = e.querySelector('style[data-href~="' + it(t.href) + '"]');
        if (r) return n.instance = r, ln(r), r;
        var o = M({}, t, { "data-href": t.href, "data-precedence": t.precedence, href: null, precedence: null });
        return r = (e.ownerDocument || e).createElement("style"), ln(r), yn(r, "style", o), ci(r, t.precedence, e), n.instance = r;
      case "stylesheet":
        o = Xo(t.href);
        var a = e.querySelector(Ua(o));
        if (a) return n.state.loading |= 4, n.instance = a, ln(a), a;
        r = im(t), (o = rt.get(o)) && Yl(r, o), a = (e.ownerDocument || e).createElement("link"), ln(a);
        var i = a;
        return i._p = new Promise(function(c, p) {
          i.onload = c, i.onerror = p;
        }), yn(a, "link", r), n.state.loading |= 4, ci(a, t.precedence, e), n.instance = a;
      case "script":
        return a = Jo(t.src), (o = e.querySelector(qa(a))) ? (n.instance = o, ln(o), o) : (r = t, (o = rt.get(a)) && (r = M({}, t), Xl(r, o)), e = e.ownerDocument || e, o = e.createElement("script"), ln(o), yn(o, "link", r), e.head.appendChild(o), n.instance = o);
      case "void":
        return null;
      default:
        throw Error(u(443, n.type));
    }
    else n.type === "stylesheet" && (n.state.loading & 4) === 0 && (r = n.instance, n.state.loading |= 4, ci(r, t.precedence, e));
    return n.instance;
  }
  function ci(e, n, t) {
    for (var r = t.querySelectorAll('link[rel="stylesheet"][data-precedence],style[data-precedence]'), o = r.length ? r[r.length - 1] : null, a = o, i = 0; i < r.length; i++) {
      var c = r[i];
      if (c.dataset.precedence === n) a = c;
      else if (a !== o) break;
    }
    a ? a.parentNode.insertBefore(e, a.nextSibling) : (n = t.nodeType === 9 ? t.head : t, n.insertBefore(e, n.firstChild));
  }
  function Yl(e, n) {
    e.crossOrigin == null && (e.crossOrigin = n.crossOrigin), e.referrerPolicy == null && (e.referrerPolicy = n.referrerPolicy), e.title == null && (e.title = n.title);
  }
  function Xl(e, n) {
    e.crossOrigin == null && (e.crossOrigin = n.crossOrigin), e.referrerPolicy == null && (e.referrerPolicy = n.referrerPolicy), e.integrity == null && (e.integrity = n.integrity);
  }
  var di = null;
  function lm(e, n, t) {
    if (di === null) {
      var r = /* @__PURE__ */ new Map(), o = di = /* @__PURE__ */ new Map();
      o.set(t, r);
    } else o = di, r = o.get(t), r || (r = /* @__PURE__ */ new Map(), o.set(t, r));
    if (r.has(e)) return r;
    for (r.set(e, null), t = t.getElementsByTagName(e), o = 0; o < t.length; o++) {
      var a = t[o];
      if (!(a[te] || a[nn] || e === "link" && a.getAttribute("rel") === "stylesheet") && a.namespaceURI !== "http://www.w3.org/2000/svg") {
        var i = a.getAttribute(n) || "";
        i = e + i;
        var c = r.get(i);
        c ? c.push(a) : r.set(i, [a]);
      }
    }
    return r;
  }
  function Jl(e, n, t) {
    e = e.ownerDocument || e, e.head.insertBefore(t, n === "title" ? e.querySelector("head > title") : null);
  }
  function Bv(e, n, t) {
    if (t === 1 || n.itemProp != null) return !1;
    switch (e) {
      case "meta":
      case "title":
        return !0;
      case "style":
        if (typeof n.precedence != "string" || typeof n.href != "string" || n.href === "") break;
        return !0;
      case "link":
        if (typeof n.rel != "string" || typeof n.href != "string" || n.href === "" || n.onLoad || n.onError) break;
        switch (n.rel) {
          case "stylesheet":
            return e = n.disabled, typeof n.precedence == "string" && e == null;
          default:
            return !0;
        }
      case "script":
        if (n.async && typeof n.async != "function" && typeof n.async != "symbol" && !n.onLoad && !n.onError && n.src && typeof n.src == "string") return !0;
    }
    return !1;
  }
  function cm(e, n) {
    return e === "img" && n.src != null && n.src !== "" && n.onLoad == null && n.loading !== "lazy";
  }
  function dm(e) {
    return !(e.type === "stylesheet" && (e.state.loading & 3) === 0);
  }
  function fm(e) {
    return (e.width || 100) * (e.height || 100) * (typeof devicePixelRatio == "number" ? devicePixelRatio : 1) * 0.25;
  }
  function pm(e, n) {
    typeof n.decode == "function" && (e.imgCount++, n.complete || (e.imgBytes += fm(n), e.suspenseyImages.push(n)), e = Mv.bind(e), n.decode().then(e, e));
  }
  function Pv(e, n, t, r) {
    if (t.type === "stylesheet" && (typeof r.media != "string" || matchMedia(r.media).matches !== !1) && (t.state.loading & 4) === 0) {
      if (t.instance === null) {
        var o = Xo(r.href), a = n.querySelector(Ua(o));
        if (a) {
          n = a._p, n !== null && typeof n == "object" && typeof n.then == "function" && (e.count++, e = Va.bind(e), n.then(e, e)), t.state.loading |= 4, t.instance = a, ln(a);
          return;
        }
        a = n.ownerDocument || n, r = im(r), (o = rt.get(o)) && Yl(r, o), a = a.createElement("link"), ln(a);
        var i = a;
        i._p = new Promise(function(c, p) {
          i.onload = c, i.onerror = p;
        }), yn(a, "link", r), t.instance = a;
      }
      e.stylesheets === null && (e.stylesheets = /* @__PURE__ */ new Map()), e.stylesheets.set(t, n), (n = t.state.preload) && (t.state.loading & 3) === 0 && (e.count++, t = Va.bind(e), n.addEventListener("load", t), n.addEventListener("error", t));
    }
  }
  var fi = 0;
  function zv(e, n) {
    return e.stylesheets && e.count === 0 && mi(e, e.stylesheets), 0 < e.count || 0 < e.imgCount ? function(t) {
      var r = setTimeout(function() {
        if (e.stylesheets && mi(e, e.stylesheets), e.unsuspend) {
          var a = e.unsuspend;
          e.unsuspend = null, a();
        }
      }, 6e4 + n);
      0 < e.imgBytes && fi === 0 && (fi = 62500 * Xg());
      var o = setTimeout(function() {
        if (e.waitingForImages = !1, e.count === 0 && (e.stylesheets && mi(e, e.stylesheets), e.unsuspend)) {
          var a = e.unsuspend;
          e.unsuspend = null, a();
        }
      }, (e.imgBytes > fi ? 50 : 800) + n);
      return e.unsuspend = t, function() {
        e.unsuspend = null, clearTimeout(r), clearTimeout(o);
      };
    } : null;
  }
  function mm(e) {
    if (e.count === 0 && (e.imgCount === 0 || !e.waitingForImages)) {
      if (e.stylesheets) mi(e, e.stylesheets);
      else if (e.unsuspend) {
        var n = e.unsuspend;
        e.unsuspend = null, n();
      }
    }
  }
  function Va() {
    this.count--, mm(this);
  }
  function Mv() {
    this.imgCount--, mm(this);
  }
  var pi = null;
  function mi(e, n) {
    e.stylesheets = null, e.unsuspend !== null && (e.count++, pi = /* @__PURE__ */ new Map(), n.forEach(Ov, e), pi = null, Va.call(e));
  }
  function Ov(e, n) {
    if (!(n.state.loading & 4)) {
      var t = pi.get(e);
      if (t) var r = t.get(null);
      else {
        t = /* @__PURE__ */ new Map(), pi.set(e, t);
        for (var o = e.querySelectorAll("link[data-precedence],style[data-precedence]"), a = 0; a < o.length; a++) {
          var i = o[a];
          (i.nodeName === "LINK" || i.getAttribute("media") !== "not all") && (t.set(i.dataset.precedence, i), r = i);
        }
        r && t.set(null, r);
      }
      o = n.instance, i = o.getAttribute("data-precedence"), a = t.get(i) || r, a === r && t.set(null, o), t.set(i, o), this.count++, r = Va.bind(this), o.addEventListener("load", r), o.addEventListener("error", r), a ? a.parentNode.insertBefore(o, a.nextSibling) : (e = e.nodeType === 9 ? e.head : e, e.insertBefore(o, e.firstChild)), n.state.loading |= 4;
    }
  }
  var Zo = { $$typeof: Ke, Provider: null, Consumer: null, _currentValue: Tn, _currentValue2: Tn, _threadCount: 0 };
  function jv(e, n, t, r, o, a, i, c, p) {
    this.tag = 1, this.containerInfo = e, this.pingCache = this.current = this.pendingChildren = null, this.timeoutHandle = -1, this.callbackNode = this.next = this.pendingContext = this.context = this.cancelPendingCommit = null, this.callbackPriority = 0, this.expirationTimes = Jt(-1), this.entangledLanes = this.shellSuspendCounter = this.errorRecoveryDisabledLanes = this.expiredLanes = this.warmLanes = this.pingedLanes = this.suspendedLanes = this.pendingLanes = 0, this.entanglements = Jt(0), this.hiddenUpdates = Jt(null), this.identifierPrefix = r, this.onUncaughtError = o, this.onCaughtError = a, this.onRecoverableError = i, this.pooledCache = null, this.pooledCacheLanes = 0, this.formState = p, this.transitionTypes = null, this.incompleteTransitions = /* @__PURE__ */ new Map();
  }
  function hm(e, n, t, r, o, a, i, c, p, k, x, A) {
    return e = new jv(e, n, t, i, p, k, x, A, c), n = 1, a === !0 && (n |= 24), a = Bn(3, null, null, n), e.current = a, a.stateNode = e, n = fu(), n.refCount++, e.pooledCache = n, n.refCount++, a.memoizedState = { element: r, isDehydrated: t, cache: n }, gu(a), e;
  }
  function gm(e) {
    return e ? (e = Co, e) : Co;
  }
  function vm(e, n, t, r, o, a) {
    o = gm(o), r.context === null ? r.context = o : r.pendingContext = o, r = ur(n), r.payload = { element: t }, a = a === void 0 ? null : a, a !== null && (r.callback = a), t = lr(e, r, n), t !== null && (On(t, e, n), wa(t, e, n));
  }
  function ym(e, n) {
    if (e = e.memoizedState, e !== null && e.dehydrated !== null) {
      var t = e.retryLane;
      e.retryLane = t !== 0 && t < n ? t : n;
    }
  }
  function Zl(e, n) {
    ym(e, n), (e = e.alternate) && ym(e, n);
  }
  function bm(e) {
    if (e.tag === 13 || e.tag === 31) {
      var n = jr(e, 67108864);
      n !== null && On(n, e, 67108864), Zl(e, 67108864);
    }
  }
  function km(e) {
    if (e.tag === 13 || e.tag === 31) {
      var n = Vn();
      n = mo(n);
      var t = jr(e, n);
      t !== null && On(t, e, n), Zl(e, n);
    }
  }
  var ea = !0;
  function Tv(e, n, t, r) {
    var o = U.T;
    U.T = null;
    var a = se.p;
    try {
      se.p = 2, ec(e, n, t, r);
    } finally {
      se.p = a, U.T = o;
    }
  }
  function Lv(e, n, t, r) {
    var o = U.T;
    U.T = null;
    var a = se.p;
    try {
      se.p = 8, ec(e, n, t, r);
    } finally {
      se.p = a, U.T = o;
    }
  }
  function ec(e, n, t, r) {
    if (ea) {
      var o = nc(r);
      if (o === null) Ol(e, n, r, hi, t), Em(e, r);
      else if (Rv(o, e, n, t, r)) r.stopPropagation();
      else if (Em(e, r), n & 4 && -1 < Iv.indexOf(e)) {
        for (; o !== null; ) {
          var a = Ge(o);
          if (a !== null) switch (a.tag) {
            case 3:
              if (a = a.stateNode, a.current.memoizedState.isDehydrated) {
                var i = At(a.pendingLanes);
                if (i !== 0) {
                  var c = a;
                  for (c.pendingLanes |= 2, c.entangledLanes |= 2; i; ) {
                    var p = 1 << 31 - Sn(i);
                    c.entanglements[1] |= p, i &= ~p;
                  }
                  Ft(a), (Be & 6) === 0 && (ei = wn() + 500, Ta(0));
                }
              }
              break;
            case 31:
            case 13:
              c = jr(a, 2), c !== null && On(c, a, 2), ri(), Zl(a, 2);
          }
          if (a = nc(r), a === null && Ol(e, n, r, hi, t), a === o) break;
          o = a;
        }
        o !== null && r.stopPropagation();
      } else Ol(e, n, r, null, t);
    }
  }
  function nc(e) {
    return e = Ii(e), tc(e);
  }
  var hi = null;
  function tc(e) {
    if (hi = null, e = de(e), e !== null) {
      var n = m(e);
      if (n === null) e = null;
      else {
        var t = n.tag;
        if (t === 13) {
          if (e = C(n), e !== null) return e;
          e = null;
        } else if (t === 31) {
          if (e = D(n), e !== null) return e;
          e = null;
        } else if (t === 3) {
          if (n.stateNode.current.memoizedState.isDehydrated) return n.tag === 3 ? n.stateNode.containerInfo : null;
          e = null;
        } else n !== e && (e = null);
      }
    }
    return hi = e, null;
  }
  function wm(e) {
    switch (e) {
      case "beforetoggle":
      case "cancel":
      case "click":
      case "close":
      case "contextmenu":
      case "copy":
      case "cut":
      case "auxclick":
      case "dblclick":
      case "dragend":
      case "dragstart":
      case "drop":
      case "focusin":
      case "focusout":
      case "input":
      case "invalid":
      case "keydown":
      case "keypress":
      case "keyup":
      case "mousedown":
      case "mouseup":
      case "paste":
      case "pause":
      case "play":
      case "pointercancel":
      case "pointerdown":
      case "pointerup":
      case "ratechange":
      case "reset":
      case "seeked":
      case "submit":
      case "toggle":
      case "touchcancel":
      case "touchend":
      case "touchstart":
      case "volumechange":
      case "change":
      case "selectionchange":
      case "textInput":
      case "compositionstart":
      case "compositionend":
      case "compositionupdate":
      case "beforeblur":
      case "afterblur":
      case "beforeinput":
      case "blur":
      case "fullscreenchange":
      case "fullscreenerror":
      case "focus":
      case "hashchange":
      case "popstate":
      case "select":
      case "selectstart":
        return 2;
      case "drag":
      case "dragenter":
      case "dragexit":
      case "dragleave":
      case "dragover":
      case "mousemove":
      case "mouseout":
      case "mouseover":
      case "pointermove":
      case "pointerout":
      case "pointerover":
      case "resize":
      case "scroll":
      case "touchmove":
      case "wheel":
      case "mouseenter":
      case "mouseleave":
      case "pointerenter":
      case "pointerleave":
        return 8;
      case "message":
        switch (Fi()) {
          case Xa:
            return 2;
          case Dr:
            return 8;
          case io:
          case Di:
            return 32;
          case Gn:
            return 268435456;
          default:
            return 32;
        }
      default:
        return 32;
    }
  }
  var rc = !1, wr = null, Er = null, _r = null, Ha = /* @__PURE__ */ new Map(), Ka = /* @__PURE__ */ new Map(), Sr = [], Iv = "mousedown mouseup touchcancel touchend touchstart auxclick dblclick pointercancel pointerdown pointerup dragend dragstart drop compositionend compositionstart keydown keypress keyup input textInput copy cut paste click change contextmenu reset".split(" ");
  function Em(e, n) {
    switch (e) {
      case "focusin":
      case "focusout":
        wr = null;
        break;
      case "dragenter":
      case "dragleave":
        Er = null;
        break;
      case "mouseover":
      case "mouseout":
        _r = null;
        break;
      case "pointerover":
      case "pointerout":
        Ha.delete(n.pointerId);
        break;
      case "gotpointercapture":
      case "lostpointercapture":
        Ka.delete(n.pointerId);
    }
  }
  function Wa(e, n, t, r, o, a) {
    return e === null || e.nativeEvent !== a ? (e = { blockedOn: n, domEventName: t, eventSystemFlags: r, nativeEvent: a, targetContainers: [o] }, n !== null && (n = Ge(n), n !== null && bm(n)), e) : (e.eventSystemFlags |= r, n = e.targetContainers, o !== null && n.indexOf(o) === -1 && n.push(o), e);
  }
  function Rv(e, n, t, r, o) {
    switch (n) {
      case "focusin":
        return wr = Wa(wr, e, n, t, r, o), !0;
      case "dragenter":
        return Er = Wa(Er, e, n, t, r, o), !0;
      case "mouseover":
        return _r = Wa(_r, e, n, t, r, o), !0;
      case "pointerover":
        var a = o.pointerId;
        return Ha.set(a, Wa(Ha.get(a) || null, e, n, t, r, o)), !0;
      case "gotpointercapture":
        return a = o.pointerId, Ka.set(a, Wa(Ka.get(a) || null, e, n, t, r, o)), !0;
    }
    return !1;
  }
  function _m(e) {
    var n = de(e.target);
    if (n !== null) {
      var t = m(n);
      if (t !== null) {
        if (n = t.tag, n === 13) {
          if (n = C(t), n !== null) {
            e.blockedOn = n, aa(e.priority, function() {
              km(t);
            });
            return;
          }
        } else if (n === 31) {
          if (n = D(t), n !== null) {
            e.blockedOn = n, aa(e.priority, function() {
              km(t);
            });
            return;
          }
        } else if (n === 3 && t.stateNode.current.memoizedState.isDehydrated) {
          e.blockedOn = t.tag === 3 ? t.stateNode.containerInfo : null;
          return;
        }
      }
    }
    e.blockedOn = null;
  }
  function gi(e) {
    if (e.blockedOn !== null) return !1;
    for (var n = e.targetContainers; 0 < n.length; ) {
      var t = nc(e.nativeEvent);
      if (t === null) {
        t = e.nativeEvent;
        var r = new t.constructor(t.type, t);
        Li = r, t.target.dispatchEvent(r), Li = null;
      } else return n = Ge(t), n !== null && bm(n), e.blockedOn = t, !1;
      n.shift();
    }
    return !0;
  }
  function Sm(e, n, t) {
    gi(e) && t.delete(n);
  }
  function $v() {
    rc = !1, wr !== null && gi(wr) && (wr = null), Er !== null && gi(Er) && (Er = null), _r !== null && gi(_r) && (_r = null), Ha.forEach(Sm), Ka.forEach(Sm);
  }
  function vi(e, n) {
    e.blockedOn === n && (e.blockedOn = null, rc || (rc = !0, l.unstable_scheduleCallback(l.unstable_NormalPriority, $v)));
  }
  var yi = null;
  function Cm(e) {
    yi !== e && (yi = e, l.unstable_scheduleCallback(l.unstable_NormalPriority, function() {
      yi === e && (yi = null);
      for (var n = 0; n < e.length; n += 3) {
        var t = e[n], r = e[n + 1], o = e[n + 2];
        if (typeof r != "function") {
          if (tc(r || t) === null) continue;
          break;
        }
        var a = Ge(t);
        a !== null && (e.splice(n, 3), n -= 3, Tu(a, { pending: !0, data: o, method: t.method, action: r }, r, o));
      }
    }));
  }
  function na(e) {
    function n(p) {
      return vi(p, e);
    }
    wr !== null && vi(wr, e), Er !== null && vi(Er, e), _r !== null && vi(_r, e), Ha.forEach(n), Ka.forEach(n);
    for (var t = 0; t < Sr.length; t++) {
      var r = Sr[t];
      r.blockedOn === e && (r.blockedOn = null);
    }
    for (; 0 < Sr.length && (t = Sr[0], t.blockedOn === null); ) _m(t), t.blockedOn === null && Sr.shift();
    if (t = (e.ownerDocument || e).$$reactFormReplay, t != null) for (r = 0; r < t.length; r += 3) {
      var o = t[r], a = t[r + 1], i = o[pn] || null;
      if (typeof a == "function") i || Cm(t);
      else if (i) {
        var c = null;
        if (a && a.hasAttribute("formAction")) {
          if (o = a, i = a[pn] || null) c = i.formAction;
          else if (tc(o) !== null) continue;
        } else c = i.action;
        typeof c == "function" ? t[r + 1] = c : (t.splice(r, 3), r -= 3), Cm(t);
      }
    }
  }
  function xm() {
    function e(a) {
      a.canIntercept && a.info === "react-transition" && a.intercept({ handler: function() {
        return new Promise(function(i) {
          return o = i;
        });
      }, focusReset: "manual", scroll: "manual" });
    }
    function n() {
      o !== null && (o(), o = null), r || setTimeout(t, 20);
    }
    function t() {
      if (!r && !navigation.transition) {
        var a = navigation.currentEntry;
        a && a.url != null && navigation.navigate(a.url, { state: a.getState(), info: "react-transition", history: "replace" });
      }
    }
    if (typeof navigation == "object") {
      var r = !1, o = null;
      return navigation.addEventListener("navigate", e), navigation.addEventListener("navigatesuccess", n), navigation.addEventListener("navigateerror", n), setTimeout(t, 100), function() {
        r = !0, navigation.removeEventListener("navigate", e), navigation.removeEventListener("navigatesuccess", n), navigation.removeEventListener("navigateerror", n), o !== null && (o(), o = null);
      };
    }
  }
  function oc(e) {
    this._internalRoot = e;
  }
  bi.prototype.render = oc.prototype.render = function(e) {
    var n = this._internalRoot;
    if (n === null) throw Error(u(409));
    var t = n.current, r = Vn();
    vm(t, r, e, n, null, null);
  }, bi.prototype.unmount = oc.prototype.unmount = function() {
    var e = this._internalRoot;
    if (e !== null) {
      this._internalRoot = null;
      var n = e.containerInfo;
      vm(e.current, 2, null, e, null, null), ri(), n[Bt] = null;
    }
  };
  function bi(e) {
    this._internalRoot = e;
  }
  bi.prototype.unstable_scheduleHydration = function(e) {
    if (e) {
      var n = oa();
      e = { blockedOn: null, target: e, priority: n };
      for (var t = 0; t < Sr.length && n !== 0 && n < Sr[t].priority; t++) ;
      Sr.splice(t, 0, e), t === 0 && _m(e);
    }
  };
  var Fm = s.version;
  if (Fm !== "19.3.1") throw Error(u(527, Fm, "19.3.1"));
  se.findDOMNode = function(e) {
    var n = e._reactInternals;
    if (n === void 0) throw typeof e.render == "function" ? Error(u(188)) : (e = Object.keys(e).join(","), Error(u(268, e)));
    return e = P(n), e = e !== null ? F(e) : null, e = e === null ? null : e.stateNode, e;
  };
  var Uv = { bundleType: 0, version: "19.3.1", rendererPackageName: "react-dom", currentDispatcherRef: U, reconcilerVersion: "19.3.1" };
  if (typeof __REACT_DEVTOOLS_GLOBAL_HOOK__ < "u") {
    var ki = __REACT_DEVTOOLS_GLOBAL_HOOK__;
    if (!ki.isDisabled && ki.supportsFiber) try {
      Nr = ki.inject(Uv), _n = ki;
    } catch {
    }
  }
  return Qa.createRoot = function(e, n) {
    if (!f(e)) throw Error(u(299));
    var t = !1, r = "", o = gf, a = vf, i = yf;
    return n != null && (n.unstable_strictMode === !0 && (t = !0), n.identifierPrefix !== void 0 && (r = n.identifierPrefix), n.onUncaughtError !== void 0 && (o = n.onUncaughtError), n.onCaughtError !== void 0 && (a = n.onCaughtError), n.onRecoverableError !== void 0 && (i = n.onRecoverableError)), n = hm(e, 1, !1, null, null, t, r, null, o, a, i, xm), e[Bt] = n.current, Ml(e), new oc(n);
  }, Qa.hydrateRoot = function(e, n, t) {
    if (!f(e)) throw Error(u(299));
    var r = !1, o = "", a = gf, i = vf, c = yf, p = null;
    return t != null && (t.unstable_strictMode === !0 && (r = !0), t.identifierPrefix !== void 0 && (o = t.identifierPrefix), t.onUncaughtError !== void 0 && (a = t.onUncaughtError), t.onCaughtError !== void 0 && (i = t.onCaughtError), t.onRecoverableError !== void 0 && (c = t.onRecoverableError), t.formState !== void 0 && (p = t.formState)), n = hm(e, 1, !0, n, t ?? null, r, o, p, a, i, c, xm), n.context = gm(null), t = n.current, r = Vn(), r = mo(r), o = ur(r), o.callback = null, lr(t, o, r), t = r, n.current.lanes = t, Br(n, t), Ft(n), e[Bt] = n.current, Ml(e), new bi(n);
  }, Qa.version = "19.3.1", Qa;
}
var $m;
function e0() {
  if ($m) return ac.exports;
  $m = 1;
  function l() {
    if (!(typeof __REACT_DEVTOOLS_GLOBAL_HOOK__ > "u" || typeof __REACT_DEVTOOLS_GLOBAL_HOOK__.checkDCE != "function")) try {
      __REACT_DEVTOOLS_GLOBAL_HOOK__.checkDCE(l);
    } catch (s) {
      console.error(s);
    }
  }
  return l(), ac.exports = Zv(), ac.exports;
}
var n0 = e0(), R = hc();
function dc(l, s, d, u = !1) {
  if (!s.length) return l;
  const f = new Map(l.map((m) => [d(m), m]));
  for (const m of s) (!u || !f.has(d(m))) && f.set(d(m), m);
  return [...f.values()];
}
function Um(l, s, d, u, f = !1) {
  if (!s.length) return l;
  if (!f && l.length > 0) {
    let m = l[l.length - 1], C = !0;
    for (let D = 0; D < s.length; D++) {
      if (u(m, s[D]) >= 0) {
        C = !1;
        break;
      }
      m = s[D];
    }
    if (C) return [...l, ...s];
  }
  return dc(l, s, d, f).sort(u);
}
const t0 = (l, s) => l.id - s.id, r0 = (l, s) => (l.message_seq ?? 0) - (s.message_seq ?? 0) || l.ordinal - s.ordinal;
function o0(l, s, d = !1) {
  if (!s || Object.keys(s).length === 0) return l;
  const u = { ...l ?? {} };
  for (const [f, m] of Object.entries(s)) (!d || !(f in u)) && (u[f] = m);
  return u;
}
function oh(l, s, d = !1) {
  const u = o0(l.run_steps, s.run_steps, d);
  return { ...l, messages: Um(l.messages, s.messages, (f) => f.id, t0, d), runs: s.runs.length === 0 ? l.runs : d ? dc(s.runs, l.runs, (f) => f.id) : dc(l.runs, s.runs, (f) => f.id), calls: Um(l.calls, s.calls, (f) => f.id, r0, d), ...u !== void 0 ? { run_steps: u } : {} };
}
function a0(l, s) {
  if (s.reset || s.from_cursor !== l.cursor || s.next_cursor < l.cursor || s.has_more && s.next_cursor === l.cursor || s.session.id !== l.session.id) throw new Error("conversation_cursor_mismatch");
  const { reset: d, from_cursor: u, next_cursor: f, has_more: m, ...C } = s, D = oh(l, s);
  return { ...D, ...C, messages: D.messages, runs: D.runs, calls: D.calls, ...D.run_steps !== void 0 ? { run_steps: D.run_steps } : {}, cursor: f, history: l.history };
}
const s0 = "__new__", ah = "nova-drafts";
function i0(l, s) {
  var d, u, f;
  switch (s.type) {
    case "text": {
      if ((l.drafts[s.key] ?? "") === s.value) return l;
      const m = ((d = l.revisions) == null ? void 0 : d[s.key]) ?? 0;
      return { ...l, drafts: { ...l.drafts, [s.key]: s.value }, revisions: { ...l.revisions ?? {}, [s.key]: m + 1 } };
    }
    case "images_add": {
      const m = l.images[s.key] ?? [], C = s.maxAttachments ?? 8;
      if (m.length + s.images.length > C) throw new Error(`每条消息最多${C}个附件`);
      return { ...l, images: { ...l.images, [s.key]: [...m, ...s.images] } };
    }
    case "image_remove":
      return { ...l, images: { ...l.images, [s.key]: (l.images[s.key] ?? []).filter((m) => m.key !== s.imageKey) } };
    case "move": {
      if (s.from === s.to) return l;
      const m = { ...l.drafts }, C = { ...l.images }, D = { ...l.revisions ?? {} };
      if (m[s.to] || (u = C[s.to]) != null && u.length) throw new Error("目标会话已有草稿");
      return m[s.to] = m[s.from] ?? "", C[s.to] = C[s.from] ?? [], D[s.to] = D[s.from] ?? 0, delete m[s.from], delete C[s.from], delete D[s.from], { drafts: m, images: C, revisions: D };
    }
    case "sent": {
      const m = ((f = l.revisions) == null ? void 0 : f[s.key]) ?? 0, C = s.revision !== void 0 ? m === s.revision && l.drafts[s.key] === s.text : l.drafts[s.key] === s.text, D = C ? { ...l.drafts, [s.key]: "" } : l.drafts, T = C ? { ...l.revisions ?? {}, [s.key]: m + 1 } : l.revisions ?? {}, P = new Set(s.imageKeys), F = { ...l.images, [s.key]: (l.images[s.key] ?? []).filter((y) => !P.has(y.key)) };
      return { drafts: D, images: F, revisions: T };
    }
    case "clear": {
      if (!(s.key in l.drafts) && !(s.key in l.images) && !(s.key in (l.revisions ?? {}))) return l;
      const m = { ...l.drafts }, C = { ...l.images }, D = { ...l.revisions ?? {} };
      return delete m[s.key], delete C[s.key], delete D[s.key], { drafts: m, images: C, revisions: D };
    }
  }
}
function qm(l = ah) {
  if (!l) return {};
  try {
    const s = JSON.parse(localStorage.getItem(l) || "{}");
    return !s || typeof s != "object" || Array.isArray(s) ? {} : Object.fromEntries(Object.entries(s).filter(([, d]) => typeof d == "string"));
  } catch {
    return {};
  }
}
function u0(l, s) {
  var ae;
  const d = s && "storageKey" in s ? s.storageKey ?? null : ah, u = (s == null ? void 0 : s.maxAttachments) ?? 8, [f, m] = R.useState(() => ({ drafts: qm(d), images: {}, revisions: {} })), C = R.useRef(f), D = R.useRef(d), T = R.useRef(/* @__PURE__ */ new Map());
  if (D.current !== d) {
    D.current = d, T.current.clear();
    const K = { drafts: qm(d), images: {}, revisions: {} };
    C.current = K, m(K);
  }
  function P(K) {
    const V = i0(C.current, K);
    C.current = V, m(V);
  }
  R.useEffect(() => {
    if (d) try {
      localStorage.setItem(d, JSON.stringify(f.drafts));
    } catch {
    }
  }, [f.drafts, d]);
  const F = l || s0;
  let y = T.current.get(F);
  y || (y = { key: F }, T.current.set(F, y));
  const j = y;
  function H() {
    return j;
  }
  return { key: F, text: f.drafts[F] ?? "", images: f.images[F] ?? [], revision: ((ae = f.revisions) == null ? void 0 : ae[F]) ?? 0, captureTarget: H, setText: (K, V) => P({ type: "text", key: (V == null ? void 0 : V.key) ?? F, value: K }), addImages: (K, V) => P({ type: "images_add", key: V.key, images: K, maxAttachments: u }), removeImage: (K, V) => P({ type: "image_remove", key: (V == null ? void 0 : V.key) ?? F, imageKey: K }), move: (K, V) => {
    P({ type: "move", from: V.key, to: K }), T.current.delete(V.key), V.key = K, T.current.set(K, V);
  }, sent: (K, V, fe, ke) => P({ type: "sent", key: fe.key, text: K, imageKeys: V, revision: ke }), clear: (K = F) => {
    P({ type: "clear", key: K }), T.current.delete(K);
  } };
}
const Ci = { "automation.cancel": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "automation.delete": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "automation.dismiss_callback": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "automation.enable": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "automation.list": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "automation.mark_seen": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "automation.preview": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "automation.retry_callback": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "automation.run_now": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "automation.save": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "automation.start": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "bridge.describe": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !0, surfaces: ["cli", "desktop", "remote"] }, "bridge.receipt": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["cli", "desktop", "remote"] }, "codegraph.refresh": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "codegraph.set_enabled": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "codegraph.status": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "credentials.audit": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "credentials.backup": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "credentials.configure": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "credentials.delete": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "credentials.lock": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "credentials.migrate_channel": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "credentials.rollback": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "credentials.save": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "credentials.status": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "credentials.unlock": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "extensions.check_update": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "extensions.install": { kind: "mutation", timeoutMs: 18e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "extensions.list": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "extensions.rollback": { kind: "mutation", timeoutMs: 6e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "extensions.status": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "extensions.uninstall": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "extensions.update": { kind: "mutation", timeoutMs: 18e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "fonts.catalog": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "fonts.css": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "fonts.download": { kind: "mutation", timeoutMs: 12e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "fonts.remove": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "memory.archive": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "memory.delete": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "memory.get": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "memory.history": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "memory.list": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "memory.migrate": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "memory.restore": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "memory.save": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "memory.similar": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "memory.tidy": { kind: "mutation", timeoutMs: 3e4, idempotent: !0, cacheable: !1, surfaces: ["desktop"] }, "memory.undo": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "model_sync.configure_auto": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "model_sync.export_onboarding": { kind: "query", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "model_sync.fetch": { kind: "mutation", timeoutMs: 6e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "model_sync.get_config": { kind: "query", timeoutMs: 15e3, idempotent: !1, cacheable: !0, surfaces: ["desktop"] }, "model_sync.import_onboarding": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "model_sync.inspect_status": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "model_sync.save_config": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "model_sync.save_key": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "model_sync.save_write_token": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "model_sync.test_connection": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "model_sync.upload": { kind: "mutation", timeoutMs: 6e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "models.batch_add_profiles": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "models.delete_channel": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "models.delete_profile": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "models.get_state": { kind: "query", timeoutMs: 15e3, idempotent: !1, cacheable: !0, surfaces: ["desktop", "remote"] }, "models.probe_channel": { kind: "stream", timeoutMs: 9e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "models.rename_profile": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "models.reorder_channels": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "models.reorder_profiles": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "models.replace_advanced_document": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "models.save_channel": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "models.save_profile": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "models.update_routing": { kind: "mutation", timeoutMs: 15e3, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "novalink.command": { kind: "mutation", timeoutMs: 6e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "projects.bind": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "projects.continue_task": { kind: "mutation", timeoutMs: 3e4, idempotent: !0, cacheable: !1, surfaces: ["desktop"] }, "projects.create": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "projects.list": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "runtime.get_options": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "runtime.update_execution_settings": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "runtime.update_options": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.answer": { kind: "mutation", timeoutMs: 3e4, idempotent: !0, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.approve": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.artifact_action": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.artifact_info": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.artifact_preview": { kind: "query", timeoutMs: 6e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.attach": { kind: "mutation", timeoutMs: 6e4, idempotent: !0, cacheable: !1, surfaces: ["desktop"] }, "sessions.attachment_preview": { kind: "query", timeoutMs: 6e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.branch": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.clipboard_files": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.compact": { kind: "mutation", timeoutMs: 9e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.continue_run": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.create": { kind: "mutation", timeoutMs: 3e4, idempotent: !0, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.delete": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.events_after": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.file_checkpoints": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.file_checkpoints_configure": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.file_restore": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.file_restore_preview": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.history": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !0, surfaces: ["desktop", "remote"] }, "sessions.list": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !0, surfaces: ["desktop", "remote"] }, "sessions.list_deleted": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.pin": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.purge": { kind: "mutation", timeoutMs: 12e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.rename": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.resolve_review": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.restore": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.resume_queue": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.select_approval_mode": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.select_model": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.select_subagent_mode": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.select_subagent_model": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.send": { kind: "mutation", timeoutMs: 3e4, idempotent: !0, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.sidebar": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.snapshot": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.source_preview": { kind: "query", timeoutMs: 6e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.stop": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.subagent_answer": { kind: "mutation", timeoutMs: 3e4, idempotent: !0, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.subagent_message": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.subagent_stop": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.sync": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop", "remote"] }, "sessions.validate_workspace": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "sessions.workspace_options": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "storage.apply_maintain": { kind: "mutation", timeoutMs: 12e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "storage.clean_evals": { kind: "mutation", timeoutMs: 12e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "storage.get_state": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !0, surfaces: ["desktop"] }, "storage.preview_maintain": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "storage.update_policy": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "storage.vacuum": { kind: "mutation", timeoutMs: 12e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "subagent_scenarios.get_state": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "subagent_scenarios.reset": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "subagent_scenarios.save": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "web_search.browser_bridge_pairing_token": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "web_search.browser_bridge_status": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "web_search.get_config": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "web_search.save_config": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "web_search.test_provider": { kind: "query", timeoutMs: 9e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "workbench.connect": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "workbench.create": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "workbench.disconnect": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "workbench.new_session": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "workbench.permission": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "workbench.send": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "workbench.state": { kind: "query", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "workbench.stop": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] }, "workbench.task": { kind: "mutation", timeoutMs: 3e4, idempotent: !1, cacheable: !1, surfaces: ["desktop"] } }, l0 = { "automation.cancel": ["ok"], "automation.delete": ["deleted"], "automation.dismiss_callback": ["ok"], "automation.enable": ["task"], "automation.list": ["tasks", "instances", "error"], "automation.mark_seen": ["ok"], "automation.preview": ["valid"], "automation.retry_callback": ["ok"], "automation.run_now": ["ok", "instance"], "automation.save": ["task"], "automation.start": ["ok"], "bridge.describe": ["plugins", "ops"], "bridge.receipt": ["found"], "codegraph.refresh": ["status"], "codegraph.set_enabled": ["status"], "codegraph.status": ["status"], "credentials.audit": ["entries"], "credentials.backup": ["filename", "size", "sha256", "format"], "credentials.configure": ["initialized", "locked", "idle_seconds", "presets", "cards"], "credentials.delete": ["initialized", "locked", "idle_seconds", "presets", "cards"], "credentials.lock": ["initialized", "locked", "idle_seconds", "presets", "cards"], "credentials.migrate_channel": ["channel", "reference", "models_state", "vault"], "credentials.rollback": ["initialized", "locked", "idle_seconds", "presets", "cards"], "credentials.save": ["initialized", "locked", "idle_seconds", "presets", "cards"], "credentials.status": ["initialized", "locked", "idle_seconds", "presets", "cards"], "credentials.unlock": ["initialized", "locked", "idle_seconds", "presets", "cards"], "extensions.check_update": ["id", "platform", "current_version", "managed_installed", "latest_compatible_version", "latest_upstream_version", "update_available", "asset_available", "asset_name", "asset_size", "release_url", "published_at"], "extensions.install": ["extension", "action", "changed"], "extensions.list": ["extensions", "total_managed_bytes", "platform"], "extensions.rollback": ["extension", "action", "changed"], "extensions.status": ["extension"], "extensions.uninstall": ["extension", "action", "changed"], "extensions.update": ["extension", "action", "changed"], "fonts.catalog": ["fonts", "cache_bytes"], "fonts.css": ["id", "family", "css"], "fonts.download": ["id", "family", "bytes", "files", "catalog"], "fonts.remove": ["id", "removed", "catalog"], "memory.archive": ["result", "health"], "memory.delete": ["result", "health"], "memory.get": ["entry"], "memory.history": ["history"], "memory.list": ["entries", "health", "workspace", "warning"], "memory.migrate": ["migration", "health"], "memory.restore": ["result", "entry", "health"], "memory.save": ["result", "entry", "health"], "memory.similar": ["similar"], "memory.tidy": ["accepted"], "memory.undo": ["result", "health"], "model_sync.configure_auto": ["sync_url", "effective_url", "env_url_override", "credential_storage_supported", "key_configured", "key_source", "key_preview", "write_key_configured", "write_key_source", "write_key_preview", "can_upload", "configured", "auto_sync"], "model_sync.export_onboarding": ["code"], "model_sync.fetch": ["changed", "version", "message"], "model_sync.get_config": ["sync_url", "effective_url", "env_url_override", "credential_storage_supported", "key_configured", "key_source", "key_preview", "write_key_configured", "write_key_source", "write_key_preview", "can_upload", "configured", "auto_sync"], "model_sync.import_onboarding": ["sync_url", "effective_url", "env_url_override", "credential_storage_supported", "key_configured", "key_source", "key_preview", "write_key_configured", "write_key_source", "write_key_preview", "can_upload", "configured", "auto_sync"], "model_sync.inspect_status": ["state", "in_sync", "local_exists", "remote_exists", "can_upload", "latency_ms"], "model_sync.save_config": ["sync_url", "effective_url", "env_url_override", "credential_storage_supported", "key_configured", "key_source", "key_preview", "write_key_configured", "write_key_source", "write_key_preview", "can_upload", "configured", "auto_sync"], "model_sync.save_key": ["sync_url", "effective_url", "env_url_override", "credential_storage_supported", "key_configured", "key_source", "key_preview", "write_key_configured", "write_key_source", "write_key_preview", "can_upload", "configured", "auto_sync"], "model_sync.save_write_token": ["sync_url", "effective_url", "env_url_override", "credential_storage_supported", "key_configured", "key_source", "key_preview", "write_key_configured", "write_key_source", "write_key_preview", "can_upload", "configured", "auto_sync"], "model_sync.test_connection": ["ok", "remote_exists", "can_upload", "steps"], "model_sync.upload": ["uploaded", "pending_confirmation", "version", "sha256_short", "size", "message"], "models.batch_add_profiles": ["revision", "default_profile", "channels", "profiles", "selection", "fallbacks", "session_pool", "defaults", "tags", "settings"], "models.delete_channel": ["revision", "default_profile", "channels", "profiles", "selection", "fallbacks", "session_pool", "defaults", "tags", "settings"], "models.delete_profile": ["revision", "default_profile", "channels", "profiles", "selection", "fallbacks", "session_pool", "defaults", "tags", "settings"], "models.get_state": ["revision", "default_profile", "channels", "profiles", "selection", "fallbacks", "session_pool", "defaults", "tags", "settings"], "models.rename_profile": ["revision", "default_profile", "channels", "profiles", "selection", "fallbacks", "session_pool", "defaults", "tags", "settings"], "models.reorder_channels": ["revision", "default_profile", "channels", "profiles", "selection", "fallbacks", "session_pool", "defaults", "tags", "settings"], "models.reorder_profiles": ["revision", "default_profile", "channels", "profiles", "selection", "fallbacks", "session_pool", "defaults", "tags", "settings"], "models.replace_advanced_document": ["revision", "default_profile", "channels", "profiles", "selection", "fallbacks", "session_pool", "defaults", "tags", "settings"], "models.save_channel": ["revision", "default_profile", "channels", "profiles", "selection", "fallbacks", "session_pool", "defaults", "tags", "settings"], "models.save_profile": ["revision", "default_profile", "channels", "profiles", "selection", "fallbacks", "session_pool", "defaults", "tags", "settings"], "models.update_routing": ["revision", "default_profile", "channels", "profiles", "selection", "fallbacks", "session_pool", "defaults", "tags", "settings"], "novalink.command": ["enabled", "state", "portal", "code", "device", "paired", "workloads", "capabilities", "auto_connect", "error"], "projects.bind": ["project", "ready", "active_attempts", "blocked", "awaiting_review", "completed", "unfinished", "reviews"], "projects.continue_task": ["accepted"], "projects.create": ["project", "ready", "active_attempts", "blocked", "awaiting_review", "completed", "unfinished", "reviews"], "projects.list": ["projects"], "runtime.get_options": ["options", "features", "execution_settings", "settings_revision"], "runtime.update_execution_settings": ["options", "features", "execution_settings", "settings_revision"], "runtime.update_options": ["options", "features", "execution_settings", "settings_revision"], "sessions.answer": ["accepted"], "sessions.approve": ["accepted"], "sessions.artifact_action": ["ok"], "sessions.artifact_info": ["index", "path", "title", "role", "state", "kind", "openable"], "sessions.artifact_preview": ["kind"], "sessions.attach": ["id", "name"], "sessions.attachment_preview": ["kind", "name", "media_type", "format", "byte_count", "url"], "sessions.branch": ["session", "draft", "snapshot"], "sessions.clipboard_files": ["paths"], "sessions.compact": ["result", "snapshot"], "sessions.continue_run": ["accepted"], "sessions.create": ["session", "messages", "calls", "runs", "run_steps", "history", "cursor", "busy", "queued_count", "approval_mode", "file_scope", "trusted_paths_count"], "sessions.delete": ["deleted"], "sessions.events_after": ["events", "next_cursor", "has_more"], "sessions.file_checkpoints": ["enabled", "checkpoints", "scope"], "sessions.file_checkpoints_configure": ["enabled", "checkpoints", "scope"], "sessions.file_restore": ["status", "error", "completed", "undo"], "sessions.file_restore_preview": ["id", "target", "changes"], "sessions.history": ["messages", "calls", "runs", "run_steps", "history"], "sessions.list": ["sessions", "demo", "features"], "sessions.list_deleted": ["deleted"], "sessions.pin": ["session", "messages", "calls", "runs", "run_steps", "history", "cursor", "busy", "queued_count", "approval_mode", "file_scope", "trusted_paths_count"], "sessions.purge": ["purged_roots", "purged_sessions", "estimated_reclaimed_bytes", "sandbox_bytes_removed", "skipped_protected"], "sessions.rename": ["session", "messages", "calls", "runs", "run_steps", "history", "cursor", "busy", "queued_count", "approval_mode", "file_scope", "trusted_paths_count"], "sessions.resolve_review": ["resolved", "snapshot"], "sessions.restore": ["restored", "session", "restored_sessions"], "sessions.resume_queue": ["accepted"], "sessions.select_approval_mode": ["session", "messages", "calls", "runs", "run_steps", "history", "cursor", "busy", "queued_count", "approval_mode", "file_scope", "trusted_paths_count"], "sessions.select_model": ["session", "messages", "calls", "runs", "run_steps", "history", "cursor", "busy", "queued_count", "approval_mode", "file_scope", "trusted_paths_count"], "sessions.select_subagent_mode": ["mode"], "sessions.select_subagent_model": ["selection"], "sessions.send": ["accepted"], "sessions.snapshot": ["session", "messages", "calls", "runs", "run_steps", "history", "cursor", "busy", "queued_count", "approval_mode", "file_scope", "trusted_paths_count"], "sessions.source_preview": ["kind", "name", "sha256", "media_type", "format", "byte_count", "url"], "sessions.stop": ["accepted"], "sessions.subagent_answer": ["accepted"], "sessions.subagent_message": ["accepted"], "sessions.subagent_stop": ["accepted"], "sessions.sync": ["reset"], "sessions.validate_workspace": ["workspace"], "sessions.workspace_options": ["scratch_root"], "storage.apply_maintain": ["report", "state"], "storage.clean_evals": ["report", "state"], "storage.get_state": ["status", "policy", "settings_revision"], "storage.preview_maintain": ["report", "state"], "storage.update_policy": ["status", "policy", "settings_revision"], "storage.vacuum": ["status", "state"], "subagent_scenarios.get_state": ["scenarios", "customized", "defaults", "limits"], "subagent_scenarios.reset": ["scenarios", "customized", "defaults", "limits"], "subagent_scenarios.save": ["scenarios", "customized", "defaults", "limits"], "web_search.browser_bridge_pairing_token": ["port", "token", "ws_secret_path"], "web_search.browser_bridge_status": ["dependencies_ok", "missing_dependencies", "driver_started", "connected", "tabs_count", "extension_dir"], "web_search.get_config": ["enabled", "search_order", "fetch_order", "map_order", "allow_firecrawl_fallback", "tavily", "tinyfish", "firecrawl"], "web_search.save_config": ["enabled", "search_order", "fetch_order", "map_order", "allow_firecrawl_fallback", "tavily", "tinyfish", "firecrawl"], "web_search.test_provider": ["ok", "provider", "mode", "elapsed_ms"], "workbench.connect": ["accepted"], "workbench.create": ["room"], "workbench.disconnect": ["accepted"], "workbench.new_session": ["accepted"], "workbench.permission": ["accepted"], "workbench.send": ["accepted"], "workbench.state": ["rooms"], "workbench.stop": ["accepted"], "workbench.task": ["accepted"] };
class _e extends Error {
  constructor(d) {
    super(d.message || d.code || "操作失败");
    Ne(this, "code");
    Ne(this, "retryable");
    Ne(this, "details");
    Ne(this, "fieldErrors");
    Ne(this, "isNovaBridgeError", !0);
    this.name = "NovaBridgeError", this.code = d.code || "bridge/internal", this.retryable = !!d.retryable, this.details = d.details, this.fieldErrors = d.field_errors;
  }
}
function gc(l) {
  if (!l || typeof l != "object") return !1;
  const s = l;
  return typeof s.code == "string" && typeof s.message == "string" && typeof s.retryable == "boolean";
}
function c0(l) {
  return l instanceof _e || !!(l && typeof l == "object" && l.isNovaBridgeError === !0 && typeof l.code == "string");
}
function xi(l, s = "bridge/internal") {
  if (c0(l)) return l;
  if (gc(l)) return new _e(l);
  if (l instanceof Error) {
    const u = l.message || String(l);
    return u.startsWith("bridge_closed:") ? new _e({ code: "bridge/transport_closed", message: u, retryable: !1 }) : new _e({ code: s, message: u, retryable: !1 });
  }
  const d = typeof l == "string" ? l : String(l ?? "操作失败");
  return d.startsWith("bridge_closed:") ? new _e({ code: "bridge/transport_closed", message: d, retryable: !1 }) : new _e({ code: s, message: d, retryable: !1 });
}
function d0(l, s) {
  const d = l0[l];
  if (!d || d.length === 0) return;
  if (!s || typeof s != "object" || Array.isArray(s)) throw new _e({ code: "bridge/output_drift", message: `接口 ${l} 返回值不是对象，请检查前后端版本同步`, retryable: !1, details: { op: l } });
  const u = s, f = d.filter((m) => !(m in u));
  if (f.length > 0) throw new _e({ code: "bridge/output_drift", message: `接口 ${l} 缺少契约字段：${f.join(", ")}`, retryable: !1, details: { op: l, missing: f } });
}
function f0(l, s = {}) {
  const d = s.validateOutput ?? !0;
  return { transport: l, async call(u, f, m) {
    const C = Ci[u], D = { ...m, timeoutMs: (m == null ? void 0 : m.timeoutMs) ?? (C == null ? void 0 : C.timeoutMs) }, T = await l.call(u, f ?? {}, D);
    return d && d0(u, T), T;
  }, stream(u, f, m) {
    const C = Ci[u], D = { ...m, timeoutMs: (m == null ? void 0 : m.timeoutMs) ?? (C == null ? void 0 : C.timeoutMs) };
    return l.stream(u, f ?? {}, D);
  }, subscribe(u) {
    return l.subscribe(u);
  }, close() {
    return l.close();
  } };
}
function Vm(l, s) {
  return l === "*" || l === s ? !0 : l.endsWith(".*") ? s.startsWith(l.slice(0, -1)) : !1;
}
class Hm {
  constructor(s) {
    Ne(this, "snapshot", { status: "idle", view: null, refreshing: !1, error: null, generation: 0, fromCache: !1 });
    Ne(this, "listeners", /* @__PURE__ */ new Set());
    Ne(this, "inFlight", null);
    Ne(this, "activeAbort", null);
    Ne(this, "rerunRequested", !1);
    Ne(this, "hasAuthoritativeView", !1);
    Ne(this, "unsubTransport", null);
    Ne(this, "disposed", !1);
    Ne(this, "getSnapshot", () => this.snapshot);
    Ne(this, "subscribe", (s) => (this.listeners.add(s), this.ensureTransportSubscription(), () => {
      this.listeners.delete(s);
    }));
    this.options = s;
  }
  emit() {
    for (const s of this.listeners) try {
      s();
    } catch {
    }
  }
  setSnapshot(s) {
    this.snapshot = { ...this.snapshot, ...s }, this.emit();
  }
  ensureTransportSubscription() {
    this.unsubTransport || this.disposed || (this.unsubTransport = this.options.transport.subscribe({ onEvent: (s) => {
      if (!(this.disposed || !this.options.topics.some((d) => Vm(d, s.topic))) && !(this.options.matchesEvent && !this.options.matchesEvent(s, this.snapshot.view))) {
        if (this.hasAuthoritativeView && this.snapshot.view && this.options.getRevision && s.payload && typeof s.payload == "object") {
          const d = s.payload.revision, u = this.options.getRevision(this.snapshot.view);
          if (typeof d == "string" && u && d === u) return;
        }
        this.refresh({ background: !0 });
      }
    }, onResync: (s) => {
      if (!this.disposed && (s.topics.includes("*") || s.topics.some((d) => this.options.topics.some((u) => Vm(u, d)))) && this.snapshot.status !== "idle")
        return this.refresh({ background: !0 }).then(() => {
        });
    } }));
  }
  seedFromCache(s) {
    return this.disposed || this.hasAuthoritativeView || this.snapshot.view !== null ? !1 : (this.ensureTransportSubscription(), this.setSnapshot({ status: "ready", view: s, fromCache: !0 }), !0);
  }
  acceptView(s) {
    this.disposed || (this.ensureTransportSubscription(), this.hasAuthoritativeView = !0, this.setSnapshot({ status: "ready", view: s, error: null, fromCache: !1, generation: this.snapshot.generation + 1 }));
  }
  ensureLoaded() {
    return this.ensureTransportSubscription(), this.inFlight ? this.inFlight : this.hasAuthoritativeView ? Promise.resolve(this.snapshot.view) : this.refresh({ background: this.snapshot.view !== null });
  }
  refresh(s) {
    if (this.ensureTransportSubscription(), this.disposed) return Promise.resolve(this.snapshot.view);
    if (this.inFlight) return this.rerunRequested = !0, this.inFlight;
    const d = !!(s != null && s.background), u = this.snapshot.generation, f = new AbortController();
    this.activeAbort = f, this.snapshot.view === null ? this.setSnapshot({ status: "loading", refreshing: !0, error: null }) : this.setSnapshot({ refreshing: !0 });
    const m = (async () => {
      try {
        const C = await this.options.fetchView(f.signal, d);
        return this.disposed ? this.snapshot.view : this.snapshot.generation !== u ? (this.snapshot.refreshing && this.setSnapshot({ refreshing: !1 }), this.snapshot.view) : (this.hasAuthoritativeView = !0, this.setSnapshot({ status: "ready", view: C, refreshing: !1, error: null, fromCache: !1, generation: this.snapshot.generation + 1 }), C);
      } catch (C) {
        if (this.disposed) return this.snapshot.view;
        const D = xi(C);
        return D.code === "bridge/cancelled" ? (this.setSnapshot({ refreshing: !1 }), this.snapshot.view) : this.snapshot.view !== null ? (this.setSnapshot({ status: "ready", refreshing: !1, error: D }), this.snapshot.view) : (this.setSnapshot({ status: "error", refreshing: !1, error: D }), null);
      } finally {
        this.activeAbort === f && (this.activeAbort = null), this.inFlight = null, this.rerunRequested && !this.disposed && (this.rerunRequested = !1, this.refresh({ background: !0 }));
      }
    })();
    return this.inFlight = m, m;
  }
  dispose() {
    var s, d;
    this.disposed = !0, (s = this.activeAbort) == null || s.abort(), this.activeAbort = null, (d = this.unsubTransport) == null || d.call(this), this.unsubTransport = null, this.listeners.clear();
  }
}
function Km(l, s) {
  const d = R.useSyncExternalStore(l.subscribe, l.getSnapshot, l.getSnapshot);
  return R.useEffect(() => {
    l.ensureLoaded();
  }, [l, !0]), { ...d, refresh: () => l.refresh({ background: !1 }) };
}
class p0 {
  constructor() {
    Ne(this, "plugins", /* @__PURE__ */ new Map());
  }
  register(s) {
    if (this.plugins.has(s.id)) throw new Error(`Duplicate frontend feature plugin id: ${s.id}`);
    return this.plugins.set(s.id, s), () => {
      this.plugins.delete(s.id);
    };
  }
  get(s) {
    return this.plugins.get(s);
  }
  list(s) {
    const d = [];
    for (const u of this.plugins.values()) s != null && s.surface && u.surfaces && !u.surfaces.includes(s.surface) || u.requiredFeature && (s == null ? void 0 : s.features) !== void 0 && !s.features[u.requiredFeature] || d.push(u);
    return d;
  }
  navEntries(s) {
    return this.list(s).filter((d) => !!d.navEntry).sort((d, u) => d.navEntry.order - u.navEntry.order || d.id.localeCompare(u.id));
  }
  settingsTabs(s) {
    return this.list(s).filter((d) => !!d.settingsTab).sort((d, u) => d.settingsTab.order - u.settingsTab.order || d.id.localeCompare(u.id));
  }
  slashCommands(s) {
    const d = [];
    for (const u of this.list(s)) u.slashCommands && d.push(...u.slashCommands);
    return d;
  }
}
class m0 extends R.Component {
  constructor() {
    super(...arguments);
    Ne(this, "state", { error: null });
    Ne(this, "handleReset", () => {
      this.setState({ error: null });
    });
  }
  static getDerivedStateFromError(d) {
    return { error: d };
  }
  componentDidCatch(d, u) {
  }
  render() {
    return this.state.error ? R.createElement("div", { role: "alert", "data-plugin-error": this.props.pluginId, className: "rounded-[12px] border border-danger/30 bg-danger-soft/50 p-4 text-[13px] text-ink space-y-2" }, R.createElement("p", { className: "font-medium text-danger" }, `插件视图「${this.props.pluginId}」渲染异常`), R.createElement("p", { className: "text-[12px] text-ink-soft break-words" }, this.state.error.message || "未知界面错误"), R.createElement("button", { type: "button", onClick: this.handleReset, className: "btn btn-secondary h-7 px-2.5 text-[12px]" }, "重试加载")) : this.props.children;
  }
}
const h0 = 2048, g0 = 320, Wm = 15e5, v0 = 6e4, fc = 1e3, y0 = 115e3, b0 = 15e3, Gm = 600;
let Qm = 0;
function k0() {
  return Qm += 1, `nl-stream-${Date.now().toString(36)}-${Qm}`;
}
function pc(l) {
  if (l === null || typeof l != "object") return JSON.stringify(l);
  if (Array.isArray(l)) return `[${l.map((d) => d === void 0 ? "null" : pc(d)).join(",")}]`;
  const s = l;
  return `{${Object.keys(s).filter((d) => s[d] !== void 0).sort().map((d) => `${JSON.stringify(d)}:${pc(s[d])}`).join(",")}}`;
}
const wi = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
function w0(l) {
  const s = new TextEncoder().encode(l);
  let d = "";
  for (let u = 0; u < s.length; u += 3) {
    const f = s[u], m = u + 1 < s.length, C = u + 2 < s.length, D = m ? s[u + 1] : 0, T = C ? s[u + 2] : 0, P = f << 16 | D << 8 | T;
    d += wi[P >> 18 & 63], d += wi[P >> 12 & 63], m && (d += wi[P >> 6 & 63]), C && (d += wi[P & 63]);
  }
  return d;
}
function Ym(l) {
  return new TextEncoder().encode(l).length;
}
function ic(l, s) {
  const d = typeof l == "number" && Number.isFinite(l) ? l : s;
  return Math.max(fc, Math.min(Math.floor(d), y0));
}
function E0(l) {
  if (!l) return !0;
  for (const s of Object.keys(l)) if (l[s] !== void 0) return !1;
  return !0;
}
function Xm(l, s) {
  const d = `/bridge/query/${l}`;
  if (E0(s)) return d;
  const u = w0(pc(s));
  return `${d}?args=${u}`;
}
function Ei(l, s) {
  if (!l || typeof l != "object") throw new _e({ code: "bridge/output_drift", message: `远程接口 ${s} 返回了非对象信封`, retryable: !1 });
  const d = l;
  if (d.ok === !0 && "result" in d) return d.result;
  throw d.ok === !1 && gc(d.error) ? new _e(d.error) : new _e({ code: "bridge/output_drift", message: `远程接口 ${s} 返回格式不符合 NOVA Bridge v2 契约`, retryable: !1 });
}
function _0(l, s) {
  return new Promise((d, u) => {
    if (s != null && s.aborted) {
      u(new _e({ code: "bridge/cancelled", message: "操作已取消", retryable: !1 }));
      return;
    }
    const f = setTimeout(() => {
      s == null || s.removeEventListener("abort", m), d();
    }, l), m = () => {
      clearTimeout(f), u(new _e({ code: "bridge/cancelled", message: "操作已取消", retryable: !1 }));
    };
    s == null || s.addEventListener("abort", m, { once: !0 });
  });
}
function sh(l) {
  if (!l || typeof l != "object") return !1;
  const s = l;
  return s.status === 502 || s.status === 503 || s.status === 504 || l instanceof TypeError;
}
function uc(l, s) {
  var d;
  if (l instanceof _e) return l;
  if (l && typeof l == "object") {
    const u = l;
    if (u.payload && gc(u.payload.error)) return new _e(u.payload.error);
    if ((d = s.signal) != null && d.aborted) return new _e({ code: "bridge/cancelled", message: "操作已取消", retryable: !1 });
    if (u.name === "AbortError") return s.background && u.syncRead === !0 && s.elapsedMs < s.timeoutMs * 0.85 ? new _e({ code: "bridge/cancelled", message: "后台读取因切换页面已取消", retryable: !0 }) : new _e({ code: "bridge/timeout", message: "远程请求超时，请核查状态后再重试", retryable: !0 });
    if (sh(l)) return new _e({ code: "bridge/timeout", message: typeof u.message == "string" && u.message ? u.message : "远程服务暂时不可用", retryable: !0 });
  }
  return xi(l);
}
function S0(l) {
  switch (l) {
    case "epoch_changed":
    case "cursor_ahead":
    case "history_gap":
    case "queue_overflow":
    case "reconnected":
    case "retry":
      return l;
    default:
      return "history_gap";
  }
}
class C0 {
  constructor(s, d) {
    Ne(this, "surface", "remote");
    Ne(this, "ctx");
    Ne(this, "documentRef");
    Ne(this, "clock");
    Ne(this, "subscribers", /* @__PURE__ */ new Set());
    Ne(this, "unsubShellEvent", null);
    Ne(this, "unsubShellResync", null);
    Ne(this, "rpcSub", null);
    Ne(this, "rpcConnecting", []);
    Ne(this, "activeStreams", /* @__PURE__ */ new Map());
    Ne(this, "closed", !1);
    Ne(this, "currentState");
    this.ctx = s, this.documentRef = (d == null ? void 0 : d.documentRef) ?? (typeof document < "u" ? document : { hidden: !1 }), this.clock = (d == null ? void 0 : d.clock) ?? (() => Date.now()), this.currentState = { kind: "ready", epoch: "", features: {} };
  }
  ensureShellSubscriptions() {
    var d;
    if (this.unsubShellEvent || this.closed) return;
    const s = ((d = this.ctx.workload) == null ? void 0 : d.id) || this.ctx.transport.workloadId || "nova";
    this.unsubShellEvent = this.ctx.onEvent((u) => {
      var m;
      if (!u || typeof u != "object" || u.workload && u.workload !== s) return;
      const f = this.normalizeShellEvent(u);
      for (const C of f) for (const D of this.subscribers) try {
        (m = D.onEvent) == null || m.call(D, C);
      } catch {
      }
    }), this.unsubShellResync = this.ctx.onResync(async (u) => {
      const f = { epoch: String((u == null ? void 0 : u.current_epoch) || ""), seq: Number((u == null ? void 0 : u.current_seq) || 0), topics: ["*"], reason: S0(u == null ? void 0 : u.reason) }, m = [];
      for (const D of this.subscribers) D.onResync && m.push(Promise.resolve().then(() => D.onResync(f)));
      if (!m.length) return;
      const C = (await Promise.allSettled(m)).find((D) => D.status === "rejected");
      if (C) throw C.reason;
    });
  }
  normalizeShellEvent(s) {
    const d = String(s.event_epoch || ""), u = Number(s.event_seq ?? s.seq ?? 0), f = s.data && typeof s.data == "object" ? s.data : {}, m = typeof f.session_id == "string" && f.session_id ? f.session_id : typeof f.session == "string" && f.session ? f.session : "", C = typeof s.topic == "string" ? s.topic : "", D = typeof s.event == "string" ? s.event : "updated";
    if (C === "sessions" || D === "session.changed" || D === "session.runtime") {
      const P = [{ epoch: d, seq: u, topic: "sessions.list", event: D, payload: f }];
      return m && P.push({ epoch: d, seq: u, topic: `session.${m}`, event: D, payload: f }), P;
    }
    if (C === "session") {
      const P = m ? `session.${m}` : "session";
      return [{ epoch: d, seq: u, topic: P, event: D, payload: f }];
    }
    const T = typeof f.bridge_topic == "string" && f.bridge_topic ? f.bridge_topic : C || D.split(".")[0] || "runtime";
    return [{ epoch: d, seq: u, topic: T, event: D, payload: f }];
  }
  async readQuerySnapshot(s, d = {}, u) {
    const f = Xm(s, d);
    if ((f.startsWith("/api/") ? f.length : f.length + 4) > g0) return null;
    const m = await this.ctx.transport.readSnapshot(f, u);
    if (!m || !m.data) return null;
    try {
      const C = Ei(m.data, s);
      return { ...m, data: C };
    } catch {
      return null;
    }
  }
  async call(s, d, u) {
    var y, j;
    if (this.closed) throw new _e({ code: "bridge/transport_closed", message: "远程连接已关闭", retryable: !1 });
    if ((y = u == null ? void 0 : u.signal) != null && y.aborted) throw new _e({ code: "bridge/cancelled", message: "操作已取消", retryable: !1 });
    const f = Ci[s], m = (f == null ? void 0 : f.kind) ?? "query";
    if (m === "stream") throw new _e({ code: "bridge/invalid_args", message: `流式操作 ${s} 必须通过 stream() 调用`, retryable: !1 });
    const C = ic(u == null ? void 0 : u.timeoutMs, (f == null ? void 0 : f.timeoutMs) ?? 3e4), D = d ?? {};
    if (m === "query") {
      const H = Xm(s, D), ae = (u == null ? void 0 : u.background) ?? !0;
      if (H.length <= h0) {
        const ke = this.clock();
        try {
          const be = await this.ctx.transport.get(H, { timeoutMs: C, signal: u == null ? void 0 : u.signal, background: ae, channelKey: `bridge:${s}`, channelLabel: s });
          return Ei(be, s);
        } catch (be) {
          throw uc(be, { signal: u == null ? void 0 : u.signal, background: ae, timeoutMs: C, elapsedMs: this.clock() - ke });
        }
      }
      const K = JSON.stringify(D);
      if (Ym(K) > Wm) throw new _e({ code: "bridge/invalid_args", message: "查询参数体积超过 1.5MB 上限", retryable: !1 });
      const V = this.clock() + C;
      let fe = null;
      for (let ke = 0; ke < 2; ke += 1) {
        const be = V - this.clock();
        if (be < fc && ke > 0) break;
        const Ue = ic(be, C), Z = this.clock();
        try {
          const le = await this.ctx.transport.post(`/bridge/query/${s}`, D, { timeoutMs: Ue, signal: u == null ? void 0 : u.signal, background: ae, channelKey: `bridge:${s}`, channelLabel: s });
          return Ei(le, s);
        } catch (le) {
          const M = uc(le, { signal: u == null ? void 0 : u.signal, background: ae, timeoutMs: Ue, elapsedMs: this.clock() - Z });
          if (fe = M, !(ke === 0 && sh(le) && !((j = u == null ? void 0 : u.signal) != null && j.aborted) && !this.documentRef.hidden && V - this.clock() > Gm + fc)) throw M;
          await _0(Gm, u == null ? void 0 : u.signal);
        }
      }
      throw fe ?? new _e({ code: "bridge/internal", message: "查询失败", retryable: !0 });
    }
    const T = JSON.stringify(D);
    if (Ym(T) > Wm) throw new _e({ code: "bridge/invalid_args", message: "请求体超过 1.5MB 上限", retryable: !1 });
    const P = {};
    if (u != null && u.idempotencyKey) {
      if (u.idempotencyKey.length > 128) throw new _e({ code: "bridge/invalid_args", message: "Idempotency-Key 长度超过 128 字符上限", retryable: !1 });
      P["Idempotency-Key"] = u.idempotencyKey;
    }
    const F = this.clock();
    try {
      const H = await this.ctx.transport.post(`/bridge/call/${s}`, D, { headers: Object.keys(P).length ? P : void 0, timeoutMs: C, signal: u == null ? void 0 : u.signal, background: !1, channelKey: `bridge:${s}`, channelLabel: s });
      return Ei(H, s);
    } catch (H) {
      throw uc(H, { signal: u == null ? void 0 : u.signal, background: !1, timeoutMs: C, elapsedMs: this.clock() - F });
    }
  }
  rejectAllStreams(s) {
    const d = new _e({ code: "bridge/transport_closed", message: s, retryable: !0 }), u = this.rpcConnecting.splice(0);
    for (const m of u) m.reject(d);
    const f = [...this.activeStreams.values()];
    this.activeStreams.clear();
    for (const m of f) m.fail(d);
  }
  handleRpcWsMessage(s) {
    if (typeof s != "string") return;
    let d;
    try {
      d = JSON.parse(s);
    } catch {
      return;
    }
    if (!d || typeof d != "object" || d.v !== 2 || typeof d.id != "string") return;
    const u = this.activeStreams.get(d.id);
    u && (d.kind === "stream_end" && this.activeStreams.delete(d.id), u.push(d));
  }
  ensureRpcSocket(s) {
    var u;
    if (this.closed) return Promise.reject(new _e({ code: "bridge/transport_closed", message: "远程连接已关闭", retryable: !1 }));
    if (this.documentRef.hidden) return Promise.reject(new _e({ code: "bridge/cancelled", message: "页面处于后台，已暂停流式连接", retryable: !0 }));
    if (s != null && s.aborted) return Promise.reject(new _e({ code: "bridge/cancelled", message: "操作已取消", retryable: !1 }));
    if ((u = this.rpcSub) != null && u.connected) return Promise.resolve(this.rpcSub);
    if (!this.rpcSub) {
      const f = this.ctx.transport.openStream("/bridge-rpc", { share: !1, channelKey: "bridge:rpc-stream", onMessage: (m) => this.handleRpcWsMessage(m), onState: () => {
        if (this.rpcSub === f && f.connected) {
          const m = this.rpcConnecting.splice(0);
          for (const C of m) C.resolve();
        }
      }, onDisconnect: () => {
        this.rpcSub === f && (this.rpcSub = null);
        try {
          f.close();
        } catch {
        }
        this.rejectAllStreams("远程流式通道已断开");
      } });
      if (this.rpcSub = f, f.open("/bridge-rpc"), f.connected) return Promise.resolve(f);
    }
    const d = this.rpcSub;
    return new Promise((f, m) => {
      let C = !1;
      const D = setTimeout(() => {
        C || (C = !0, F(), m(new _e({ code: "bridge/timeout", message: "远程流式通道建连超时", retryable: !0 })));
      }, b0), T = () => {
        C || (C = !0, F(), m(new _e({ code: "bridge/cancelled", message: "操作已取消", retryable: !1 })));
      }, P = { resolve: () => {
        C || (C = !0, F(), f(d));
      }, reject: (y) => {
        C || (C = !0, F(), m(y));
      } }, F = () => {
        clearTimeout(D), s == null || s.removeEventListener("abort", T);
        const y = this.rpcConnecting.indexOf(P);
        y >= 0 && this.rpcConnecting.splice(y, 1);
      };
      s == null || s.addEventListener("abort", T, { once: !0 }), this.rpcConnecting.push(P), d.connected && P.resolve();
    });
  }
  stream(s, d, u) {
    const f = this, m = Ci[s], C = ic(u == null ? void 0 : u.timeoutMs, (m == null ? void 0 : m.timeoutMs) ?? 9e4);
    return { [Symbol.asyncIterator]() {
      const D = k0(), T = [];
      let P = null, F = !1, y = null, j, H = !1, ae = null;
      const K = () => {
        const be = P;
        P = null, be == null || be();
      }, V = (be) => {
        if (f.activeStreams.delete(D), ae == null ? void 0 : ae.connected) try {
          ae.send(JSON.stringify({ v: 2, kind: "stream_cancel", id: D, reason: be }));
        } catch {
        }
      }, fe = () => {
        F || (F = !0, y = new _e({ code: "bridge/cancelled", message: "操作已取消", retryable: !1 }), V("user_aborted"), K());
      }, ke = () => {
        var Ue, Z;
        if (H) return;
        if (H = !0, f.documentRef.hidden) {
          F = !0, y = new _e({ code: "bridge/cancelled", message: "页面处于后台，已暂停流式连接", retryable: !0 });
          return;
        }
        if ((Ue = u == null ? void 0 : u.signal) != null && Ue.aborted) {
          F = !0, y = new _e({ code: "bridge/cancelled", message: "操作已取消", retryable: !1 });
          return;
        }
        const be = JSON.stringify({ v: 2, kind: "stream_open", id: D, op: s, args: d ?? {}, timeout_ms: C });
        if (be.length > v0) {
          F = !0, y = new _e({ code: "bridge/invalid_args", message: "流式请求帧超过 60,000 字符上限", retryable: !1 });
          return;
        }
        (Z = u == null ? void 0 : u.signal) == null || Z.addEventListener("abort", fe, { once: !0 }), f.activeStreams.set(D, { id: D, push(le) {
          var M;
          F || (le.kind === "stream_end" ? (F = !0, le.ok ? j = le.result : y = xi(le.error), (M = u == null ? void 0 : u.signal) == null || M.removeEventListener("abort", fe)) : T.push(le), K());
        }, fail(le) {
          var M;
          F || (F = !0, y = le, (M = u == null ? void 0 : u.signal) == null || M.removeEventListener("abort", fe), K());
        } }), f.ensureRpcSocket(u == null ? void 0 : u.signal).then((le) => {
          if (!F) {
            if (ae = le, !le.connected) throw new _e({ code: "bridge/transport_closed", message: "远程流式通道未连接", retryable: !0 });
            le.send(be);
          }
        }).catch((le) => {
          var M;
          f.activeStreams.delete(D), F || (F = !0, y = xi(le), (M = u == null ? void 0 : u.signal) == null || M.removeEventListener("abort", fe), K());
        });
      };
      return { async next() {
        for (ke(); T.length === 0 && !F; ) await new Promise((be) => {
          P = be;
        });
        if (T.length > 0) return { value: T.shift().data, done: !1 };
        if (y) throw y;
        return { value: j, done: !0 };
      }, async return() {
        var be;
        return F || (F = !0, (be = u == null ? void 0 : u.signal) == null || be.removeEventListener("abort", fe), V("consumer_closed"), K()), { value: void 0, done: !0 };
      } };
    } };
  }
  subscribe(s) {
    var d;
    this.ensureShellSubscriptions(), this.subscribers.add(s);
    try {
      (d = s.onStateChange) == null || d.call(s, this.currentState);
    } catch {
    }
    return () => {
      this.subscribers.delete(s);
    };
  }
  async close() {
    var d, u, f;
    if (this.closed) return;
    this.closed = !0, this.currentState = { kind: "closed", fatal: !1, reason: "closed" };
    try {
      (d = this.unsubShellEvent) == null || d.call(this);
    } catch {
    }
    this.unsubShellEvent = null;
    try {
      (u = this.unsubShellResync) == null || u.call(this);
    } catch {
    }
    this.unsubShellResync = null;
    const s = this.rpcSub;
    if (this.rpcSub = null, s) try {
      s.close();
    } catch {
    }
    this.rejectAllStreams("远程连接已关闭");
    for (const m of this.subscribers) try {
      (f = m.onStateChange) == null || f.call(m, this.currentState);
    } catch {
    }
    this.subscribers.clear();
  }
}
const x0 = [{ id: "workbench", requiredFeature: "workbench", surfaces: ["desktop", "remote"], navEntry: { icon: "workbench", label: "协作工作台", order: 10 }, toolPage: { title: "协作工作台", subtitle: "AGENT WORKBENCH", description: "AGY 主导、NOVA 助理。独立于 NOVA 单代理会话；仅手动连接官方 ACP 程序。接入尚未进行真实 AGY 兼容验证，登录和风控风险不因 ACP 消失。", disabledNotice: "协作工作台默认关闭，可在设置 → 权限与运行中开启。" }, topics: ["workbench"] }, { id: "cron", requiredFeature: "automation", surfaces: ["desktop"], navEntry: { icon: "cron", label: "定时任务", order: 20 }, toolPage: { title: "定时与 Reflect", subtitle: "AUTOMATION & REFLECT", description: "持久日程、条件观察与完成反馈。模型只能提议草稿，自动执行由你启用。桌面打开时检查日程；关闭期间不执行，重启后合并错过的触发。任务使用独立会话。提醒模式不调用模型；自动模式按每次步数和时限执行，并非费用硬上限。", disabledNotice: "定时任务与文件监控默认关闭，可在设置 → 权限与运行中开启。" }, topics: ["automation"] }, { id: "memories", surfaces: ["desktop", "remote"], navEntry: { icon: "memories", label: "记忆", order: 30 }, toolPage: { title: "记忆", subtitle: "PERSONAL MEMORY", description: "管理长期偏好、事实、操作手册与项目记忆。支持跨项目筛选、中文宽松检索、置顶核心规则、复核有效期、归档恢复、改动历史一键撤销与交互式协同整理；正文采用原子 Markdown 存储，变更在下一次模型请求生效。" }, slashCommands: [{ name: "memories", title: "个人记忆", description: "打开个人记忆管理页", keywords: ["记忆", "memory", "偏好", "手册"] }, { name: "memory-tidy", title: "协同整理记忆", description: "在当前空闲会话发起交互式长期记忆整理", keywords: ["记忆", "整理", "memory", "tidy"], requiresSession: !0 }], topics: ["memory"] }, { id: "personas", surfaces: ["desktop", "remote"], navEntry: { icon: "personas", label: "角色", order: 40 }, toolPage: { title: "角色", subtitle: "PERSONA LIBRARY", description: "了解每个角色的职责与来源，为不同任务找到合适的协作方式。本页只读，不会切换当前会话角色或启动子代理。" } }, { id: "usage", surfaces: ["desktop", "remote"], navEntry: { icon: "usage", label: "用量", order: 50 }, toolPage: { title: "用量", subtitle: "USAGE INSIGHTS", description: "从整体趋势到单次运行，了解模型消耗与缓存表现。仅统计供应商已返回的用量，不估算费用。命中率 = 缓存读取 Token / 已报告缓存的输入 Token，不含缓存写入；未报告处断线。按本地时间分桶，周一为周起点。" }, slashCommands: [{ name: "usage", title: "用量统计", description: "打开已有用量页面", keywords: ["统计", "用量", "token"], requiresSession: !0 }] }, { id: "capabilities", surfaces: ["desktop"], navEntry: { icon: "capabilities", label: "模型", order: 60 }, toolPage: { title: "模型", subtitle: "MODEL SETTINGS", description: "按渠道管理模型，直接保存后端原有配置。常用池只精简会话菜单，可随时展开全部。上下文整理与文本、图像、审批用途分别指定；图像用途仅指定路由，不额外提供生图能力。高级参数遵循后端规则。API Key 不回显，留空保留。保存不打断正在运行的请求。" }, topics: ["models", "model_sync"] }, { id: "credentials", surfaces: ["desktop"], navEntry: { icon: "credentials", label: "凭证工具箱", order: 70 }, toolPage: { title: "凭证工具箱", subtitle: "SECURE VAULT", description: "按网站或服务保存账号密码与 API 密钥，支持可读服务代号、标签、建议环境变量与输出脱敏控制。模型通过 credential_catalog 检索元数据并在 code_run 中单次注入，不能读取密值。可选记住派生解锁密钥到当前用户的 Windows 凭据管理器，实现桌面与 CLI 自动解锁，并可自由调整自动锁定时间。" }, topics: ["credentials"] }, { id: "discover", surfaces: ["desktop"], navEntry: { icon: "discover", label: "发现", order: 80, disabled: !0, disabledTitle: "后端暂不支持" } }, { id: "settings-appearance", surfaces: ["desktop", "remote"], settingsTab: { id: "appearance", label: "外观与布局", subtitle: "布局 · 配色 · 质感", description: "选择侧栏布局、明暗配色与面板质感", icon: "palette", order: 10 } }, { id: "settings-typography", surfaces: ["desktop", "remote"], settingsTab: { id: "typography", label: "字体与排版", subtitle: "字号 · 间距 · 字体", description: "调整正文字号、行距密度与中英文字体", icon: "type", order: 20 }, topics: ["fonts"] }, { id: "settings-runtime", surfaces: ["desktop"], settingsTab: { id: "runtime", label: "权限与运行", subtitle: "权限 · 工具 · 预算", description: "管理审批方式、目录权限、默认工具与预算", icon: "shield-check", order: 30 }, topics: ["runtime", "subagent_scenarios", "extensions"] }, { id: "settings-storage", surfaces: ["desktop"], settingsTab: { id: "storage", label: "存储与清理", subtitle: "空间 · 瘦身 · 回收站", description: "查看存储占用，配置自动瘦身、回收站与数据清理策略", icon: "hard-drive", order: 35 }, topics: ["storage"] }, { id: "settings-web-search", surfaces: ["desktop"], settingsTab: { id: "web-search", label: "联网与搜索", subtitle: "代理 · 账号 · 顺序", description: "配置搜索账号、API Key 与网络代理", icon: "search", order: 40 }, topics: ["web_search"] }, { id: "settings-model-sync", surfaces: ["desktop"], settingsTab: { id: "model-sync", label: "模型同步", subtitle: "域名 · 密钥 · 每日同步", description: "加密跨设备同步模型渠道、排序与路由配置", icon: "cloud", order: 50 }, topics: ["model_sync"] }, { id: "settings-remote", surfaces: ["desktop"], settingsTab: { id: "remote", label: "远程连接", subtitle: "NovaLink · 远程门户", description: "连接并管理网页或手机端远程访问", icon: "globe", order: 60 }, topics: ["novalink"] }];
let lc = null;
function F0() {
  const l = new p0();
  for (const s of x0) l.register(s);
  return l;
}
function D0() {
  return lc || (lc = F0()), lc;
}
function N0(l, s) {
  return s.flatMap((d) => {
    if (d.tool_name !== "report_task" || d.state !== "succeeded" || d.effect === "unknown") return [];
    try {
      const u = JSON.parse(d.result_json || "{}");
      return Array.isArray(u == null ? void 0 : u.artifacts) ? u.artifacts.slice(0, 20).flatMap((f, m) => {
        const C = f && typeof f == "object" ? f : {}, D = typeof f == "string" ? f : C.path;
        return typeof D != "string" || !D || D.length > 512 || typeof f == "string" && !/\.[^./\\]+$/.test(D) ? [] : [{ session: l, call: d.id, index: m, path: D, title: typeof C.title == "string" && C.title ? C.title.slice(0, 200) : D.split(/[/\\]/).at(-1) || D, role: C.role === "evidence" ? "evidence" : "deliverable" }];
      }) : [];
    } catch {
      return [];
    }
  });
}
function A0(l) {
  if (typeof l == "string") return l;
  if (Array.isArray(l)) return l.map((s) => {
    if (typeof s == "string") return s;
    if (s && typeof s == "object") {
      const d = s;
      if (typeof d.text == "string") return d.text;
      if (typeof d.content == "string") return d.content;
    }
    return "";
  }).filter(Boolean).join(`
`);
  if (l && typeof l == "object") {
    const s = l;
    if (typeof s.text == "string") return s.text;
    if (typeof s.content == "string") return s.content;
  }
  return "";
}
function B0(l) {
  return l.replace(/<summary[^>]*>[\s\S]*?<\/summary>/gi, "").trim();
}
function _i() {
  return typeof crypto < "u" && typeof crypto.randomUUID == "function" ? crypto.randomUUID() : `nl-${Date.now().toString(36)}-${Math.random().toString(16).slice(2, 10)}`;
}
function ih(l) {
  return `nova:remote:stars:v1:${l || "default"}`;
}
function Jm(l) {
  try {
    const s = localStorage.getItem(ih(l));
    if (!s) return /* @__PURE__ */ new Set();
    const d = JSON.parse(s);
    return Array.isArray(d) ? new Set(d.filter((u) => typeof u == "string")) : /* @__PURE__ */ new Set();
  } catch {
    return /* @__PURE__ */ new Set();
  }
}
function P0(l, s) {
  try {
    localStorage.setItem(ih(l), JSON.stringify([...s]));
  } catch {
  }
}
function z0(l) {
  return l === "succeeded" ? "完成" : l === "failed" ? "失败" : l === "unknown" ? "待核查" : l === "cancelled" ? "已中断" : l === "dispatch_intent" ? "执行中" : "准备中";
}
function M0(l) {
  return { ...l, key: l.upload_id };
}
function O0(l) {
  return `nova:remote:drafts:v1:${l || "default"}`;
}
function Zm(l, s) {
  return `${l}:${s}`;
}
function j0(l, s) {
  switch (s.type) {
    case "set":
      return { ...l, [s.key]: s.value };
    case "submitted":
      if (l[s.key] !== s.text || !(s.key in l)) return l;
      {
        const d = { ...l };
        return delete d[s.key], d;
      }
    case "clear_session": {
      const d = `${s.sessionId}:`;
      let u = !1;
      const f = {};
      for (const [m, C] of Object.entries(l)) m.startsWith(d) ? u = !0 : f[m] = C;
      return u ? f : l;
    }
  }
}
function T0(l) {
  const s = l.rawText.trim();
  if (!s && l.uploads.length === 0) return null;
  const d = [...l.uploads];
  return { sessionId: l.sessionId, target: l.target, rawText: l.rawText, trimmedText: s, uploads: d, uploadKeys: d.map((u) => u.key), idempotencyKey: l.idempotencyKey, revision: l.revision };
}
function eh(l, s) {
  if (l.has(s)) return new Set(l);
  const d = new Set(l);
  return d.add(s), d;
}
function nh(l, s) {
  if (!l.has(s)) return new Set(l);
  const d = new Set(l);
  return d.delete(s), d;
}
const L0 = /* @__PURE__ */ new Map([["failed", "执行失败"], ["cancelled", "已取消"], ["interrupted", "已中断"], ["needs_review", "结果待核查"]]);
function I0(l) {
  switch (l == null ? void 0 : l.split(":", 1)[0]) {
    case "TimeoutError":
      return "执行超时";
    case "ConnectionError":
      return "连接异常";
    case "PermissionError":
      return "权限不足";
    case "ValueError":
      return "数据或参数异常";
    case "RuntimeError":
      return "运行时异常";
    default:
      return "请在桌面端查看详情";
  }
}
function R0(l, s) {
  const d = /* @__PURE__ */ new Map();
  for (const f of l) d.set(f.run, f);
  const u = /* @__PURE__ */ new Map();
  for (const f of s) {
    const m = d.get(f.id), C = L0.get(f.status);
    !m || !C || u.set(m.id, f.status === "failed" ? `${C} · ${I0(f.end_reason)}` : C);
  }
  return u;
}
function $0(l) {
  const s = l.trim().toLowerCase();
  return s.startsWith("https://") || s.startsWith("http://") || s.startsWith("mailto:");
}
function eo(l, s) {
  const d = [], u = /(`[^`\n]+`|\*\*[^*\n]+\*\*|__[^_\n]+__|\*[^*\n]+\*|\[([^\]\n]+)\]\(([^)\s]+)\))/g;
  let f = 0, m, C = 0;
  for (; (m = u.exec(l)) !== null; ) {
    m.index > f && d.push(l.slice(f, m.index));
    const D = m[0], T = `${s}-${C++}`;
    if (D.startsWith("`")) d.push(E.jsx("code", { className: "nv-md-code", children: D.slice(1, -1) }, T));
    else if (D.startsWith("**") || D.startsWith("__")) d.push(E.jsx("strong", { children: D.slice(2, -2) }, T));
    else if (D.startsWith("*")) d.push(E.jsx("em", { children: D.slice(1, -1) }, T));
    else if (m[2] !== void 0 && m[3] !== void 0) {
      const P = m[2], F = m[3];
      $0(F) ? d.push(E.jsx("a", { href: F, target: "_blank", rel: "noopener noreferrer", className: "nv-md-link", children: P }, T)) : d.push(E.jsxs(R.Fragment, { children: [P, " (", F, ")"] }, T));
    }
    f = u.lastIndex;
  }
  return f < l.length && d.push(l.slice(f)), d;
}
function U0({ lang: l, code: s }) {
  const [d, u] = R.useState(!1), f = () => {
    var m;
    typeof navigator < "u" && ((m = navigator.clipboard) != null && m.writeText) && navigator.clipboard.writeText(s).then(() => {
      u(!0), setTimeout(() => u(!1), 1400);
    }).catch(() => {
    });
  };
  return E.jsxs("div", { className: "nv-md-pre-wrap", children: [E.jsxs("div", { className: "nv-md-pre-head", children: [E.jsx("span", { children: l || "code" }), E.jsx("button", { type: "button", className: "nv-md-copy", onClick: f, children: d ? "已复制" : "复制" })] }), E.jsx("pre", { className: "nv-md-pre", children: E.jsx("code", { children: s }) })] });
}
const mc = R.memo(function({ text: l }) {
  const s = l.replace(/\r\n?/g, `
`).split(`
`), d = [];
  let u = 0;
  for (; u < s.length; ) {
    const f = s[u], m = f.match(/^```([\w.+-]*)\s*$/);
    if (m) {
      const P = m[1] || "", F = [];
      for (u += 1; u < s.length && !/^```\s*$/.test(s[u]); ) F.push(s[u]), u += 1;
      u < s.length && (u += 1), d.push(E.jsx(U0, { lang: P, code: F.join(`
`) }, `code-${u}`));
      continue;
    }
    if (!f.trim()) {
      u += 1;
      continue;
    }
    if (/^(-{3,}|\*{3,}|_{3,})\s*$/.test(f.trim())) {
      d.push(E.jsx("hr", { className: "nv-md-hr" }, `hr-${u}`)), u += 1;
      continue;
    }
    const C = f.match(/^(#{1,4})\s+(.+)$/);
    if (C) {
      const P = C[1].length, F = eo(C[2].trim(), `h-${u}`);
      P === 1 ? d.push(E.jsx("h1", { className: "nv-md-h1", children: F }, `h-${u}`)) : P === 2 ? d.push(E.jsx("h2", { className: "nv-md-h2", children: F }, `h-${u}`)) : P === 3 ? d.push(E.jsx("h3", { className: "nv-md-h3", children: F }, `h-${u}`)) : d.push(E.jsx("h4", { className: "nv-md-h4", children: F }, `h-${u}`)), u += 1;
      continue;
    }
    if (/^>\s?/.test(f)) {
      const P = [], F = u;
      for (; u < s.length && /^>\s?/.test(s[u]); ) P.push(s[u].replace(/^>\s?/, "")), u += 1;
      d.push(E.jsx("blockquote", { className: "nv-md-quote", children: P.map((y, j) => E.jsx("p", { children: eo(y, `q-${F}-${j}`) }, j)) }, `q-${F}`));
      continue;
    }
    if (f.includes("|") && u + 1 < s.length && /^\s*\|?(\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$/.test(s[u + 1])) {
      const P = u, F = (H) => H.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((ae) => ae.trim()), y = F(f);
      u += 2;
      const j = [];
      for (; u < s.length && s[u].includes("|") && s[u].trim(); ) j.push(F(s[u])), u += 1;
      d.push(E.jsx("div", { className: "nv-md-table-wrap", children: E.jsxs("table", { className: "nv-md-table", children: [E.jsx("thead", { children: E.jsx("tr", { children: y.map((H, ae) => E.jsx("th", { children: eo(H, `th-${P}-${ae}`) }, ae)) }) }), E.jsx("tbody", { children: j.map((H, ae) => E.jsx("tr", { children: y.map((K, V) => E.jsx("td", { children: eo(H[V] ?? "", `td-${P}-${ae}-${V}`) }, V)) }, ae)) })] }) }, `tbl-${P}`));
      continue;
    }
    if (/^\s*[-*+]\s+/.test(f)) {
      const P = u, F = [];
      for (; u < s.length && /^\s*[-*+]\s+/.test(s[u]); ) F.push(s[u].replace(/^\s*[-*+]\s+/, "")), u += 1;
      d.push(E.jsx("ul", { className: "nv-md-list", children: F.map((y, j) => E.jsx("li", { children: eo(y, `ul-${P}-${j}`) }, j)) }, `ul-${P}`));
      continue;
    }
    if (/^\s*\d+\.\s+/.test(f)) {
      const P = u, F = [];
      for (; u < s.length && /^\s*\d+\.\s+/.test(s[u]); ) F.push(s[u].replace(/^\s*\d+\.\s+/, "")), u += 1;
      d.push(E.jsx("ol", { className: "nv-md-list is-ordered", children: F.map((y, j) => E.jsx("li", { children: eo(y, `ol-${P}-${j}`) }, j)) }, `ol-${P}`));
      continue;
    }
    const D = u, T = [];
    for (; u < s.length && s[u].trim() && !/^```/.test(s[u]) && !/^(#{1,4})\s+/.test(s[u]) && !/^>\s?/.test(s[u]) && !/^\s*[-*+]\s+/.test(s[u]) && !/^\s*\d+\.\s+/.test(s[u]); ) T.push(s[u]), u += 1;
    d.push(E.jsx("p", { className: "nv-md-p", children: T.map((P, F) => E.jsxs(R.Fragment, { children: [F > 0 && E.jsx("br", {}), eo(P, `p-${D}-${F}`)] }, F)) }, `p-${D}`));
  }
  return E.jsx("div", { className: "nv-md", children: d });
});
function q0({ previewRef: l, previewData: s, previewLoading: d, previewError: u, onClose: f }) {
  return l ? E.jsx("div", { className: "nv-modal-backdrop", role: "dialog", "aria-modal": "true", "aria-label": `产物预览：${l.title}`, children: E.jsxs("div", { className: "nv-modal", children: [E.jsxs("div", { className: "nv-modal-head", children: [E.jsx("strong", { children: l.title }), E.jsx("button", { type: "button", className: "nv-btn", onClick: f, children: "关闭" })] }), E.jsxs("div", { className: "nv-modal-body", children: [d && E.jsx("p", { style: { color: "var(--nv-ink-faint)" }, children: "正在读取产物预览…" }), u && E.jsx("div", { className: "nv-error", children: u }), (s == null ? void 0 : s.url) && s.kind === "image" && E.jsx("img", { src: s.url, alt: l.title, style: { maxWidth: "100%", borderRadius: "8px" } }), (s == null ? void 0 : s.text) !== void 0 && (l.path.toLowerCase().endsWith(".md") ? E.jsx(mc, { text: s.text }) : E.jsx("pre", { className: "nv-md-pre", children: E.jsx("code", { children: s.text }) }))] })] }) }) : null;
}
function V0({ prompt: l, stagedUploads: s, busy: d, uploading: u, sending: f, onPromptChange: m, onRemoveUpload: C, onFileUpload: D, onStop: T, onSend: P }) {
  return E.jsxs("form", { className: "nv-composer", onSubmit: (F) => {
    F.preventDefault(), P();
  }, children: [s.length > 0 && E.jsx("div", { className: "nv-row", style: { flexWrap: "wrap" }, children: s.map((F) => E.jsxs("span", { className: "nv-badge nv-upload-chip", children: [E.jsxs("span", { children: [F.name, " (", Math.max(1, Math.round(F.size / 1024)), " KB)"] }), E.jsx("button", { type: "button", "aria-label": `移除附件 ${F.name}`, className: "nv-chip-x", onClick: () => C(F.key), children: "×" })] }, F.key)) }), E.jsx("textarea", { "aria-label": "发送消息", className: "nv-textarea", placeholder: d ? "任务运行中，发送将自动排队…" : "输入消息（Ctrl+Enter 发送）…", value: l, onChange: (F) => m(F.target.value), onKeyDown: (F) => {
    (F.ctrlKey || F.metaKey) && F.key === "Enter" && (F.preventDefault(), P());
  } }), E.jsxs("div", { className: "nv-row", style: { justifyContent: "space-between" }, children: [E.jsxs("label", { className: "nv-btn", style: { display: "inline-flex", alignItems: "center", gap: "4px" }, children: [E.jsx("input", { type: "file", multiple: !0, hidden: !0, disabled: u, onChange: (F) => {
    D(F.target.files), F.target.value = "";
  } }), u ? "上传中…" : "添加附件"] }), E.jsxs("div", { className: "nv-row", children: [d && E.jsx("button", { type: "button", className: "nv-btn is-danger", onClick: T, children: "停止" }), E.jsx("button", { type: "submit", className: "nv-btn is-primary", disabled: f || u || !l.trim() && s.length === 0, children: d ? "排队发送" : "发送" })] })] })] });
}
function H0({ selectedId: l, snapshot: s, renaming: d, renameDraft: u, busyAction: f, activeSubagentCount: m, modelOptions: C, activeProfileId: D, activeProfileMeta: T, effortOptions: P, onToggleMobileMenu: F, onRenameDraftChange: y, onStartRename: j, onCancelRename: H, onSubmitRename: ae, onSelectModel: K, onSelectApprovalMode: V, onSelectSubagentMode: fe, onDeleteSession: ke }) {
  var be, Ue, Z, le, M;
  return E.jsxs("header", { className: "nv-header", children: [E.jsxs("div", { className: "nv-row", style: { minWidth: 0, flex: "1 1 200px" }, children: [E.jsx("button", { type: "button", className: "nv-btn nv-mobile-only", onClick: F, children: "会话" }), d ? E.jsxs("form", { className: "nv-rename-form", onSubmit: (W) => {
    W.preventDefault(), ae();
  }, children: [E.jsx("input", { "aria-label": "编辑会话名称", className: "nv-input", value: u, autoFocus: !0, onChange: (W) => y(W.target.value), onKeyDown: (W) => {
    W.key === "Escape" && H();
  } }), E.jsx("button", { type: "submit", className: "nv-btn is-primary", disabled: f, children: "保存" }), E.jsx("button", { type: "button", className: "nv-btn", onClick: H, children: "取消" })] }) : E.jsx("strong", { className: "nv-header-title", children: ((be = s == null ? void 0 : s.session) == null ? void 0 : be.title) || ((Ue = s == null ? void 0 : s.session) == null ? void 0 : Ue.task_preview) || "NOVA 远程工作台" }), (s == null ? void 0 : s.busy) && E.jsx("span", { className: "nv-badge is-accent", children: "运行中" }), s && s.queued_count > 0 && E.jsxs("span", { className: "nv-badge", children: ["排队 ", s.queued_count] }), m > 0 && E.jsxs("span", { className: "nv-badge is-accent", children: ["子代理 ", m] })] }), l && E.jsxs("div", { className: "nv-row", style: { flexWrap: "wrap" }, children: [C.length > 0 && E.jsx("select", { "aria-label": "模型选择", className: "nv-select", value: D, disabled: s == null ? void 0 : s.busy, onChange: (W) => K(W.target.value), children: C.map((W) => E.jsx("option", { value: W.id, children: W.id }, W.id)) }), P.length > 0 && E.jsx("select", { "aria-label": "思考强度", className: "nv-select", value: ((Z = s == null ? void 0 : s.model_selection) == null ? void 0 : Z.effort) || ((le = T == null ? void 0 : T.reasoning) == null ? void 0 : le.default) || P[0], disabled: s == null ? void 0 : s.busy, onChange: (W) => K(D, W.target.value), children: P.map((W) => E.jsxs("option", { value: W, children: ["强度: ", W] }, W)) }), E.jsxs("select", { "aria-label": "审批模式", className: "nv-select", value: (s == null ? void 0 : s.approval_mode) || "trusted", disabled: s == null ? void 0 : s.busy, onChange: (W) => V(W.target.value), children: [E.jsx("option", { value: "trusted", children: "标准审批" }), E.jsx("option", { value: "auto", children: "自动放行" })] }), E.jsxs("select", { "aria-label": "子代理模式", className: "nv-select", value: ((M = s == null ? void 0 : s.subagents) == null ? void 0 : M.mode) || "auto", disabled: s == null ? void 0 : s.busy, onChange: (W) => fe(W.target.value), children: [E.jsx("option", { value: "auto", children: "子代理: 自动" }), E.jsx("option", { value: "off", children: "子代理: 关闭" })] }), E.jsx("button", { type: "button", "aria-label": "重命名会话", className: "nv-btn", disabled: f, onClick: j, children: "重命名会话" }), E.jsx("button", { type: "button", className: "nv-btn is-danger", disabled: f || (s == null ? void 0 : s.busy), onClick: ke, children: "删除" })] })] });
}
function K0({ mobileMenuOpen: l, busyAction: s, projects: d, selectedProjectId: u, search: f, filterMode: m, sessions: C, hasMore: D, refreshing: T, onLoadMore: P, selectedId: F, starredIds: y, sessionsLoading: j, remotePluginCount: H, onCreateSession: ae, onCloseMobileMenu: K, onSelectProjectId: V, onSearchChange: fe, onFilterModeChange: ke, onSelectSession: be, onToggleStar: Ue }) {
  return E.jsxs("aside", { className: `nv-sidebar${l ? " is-open" : ""}`, "aria-label": "会话列表", children: [E.jsxs("div", { className: "nv-sidebar-head", children: [E.jsxs("div", { className: "nv-row", children: [E.jsx("button", { type: "button", className: "nv-btn is-primary", style: { flex: 1 }, disabled: s, onClick: ae, children: "+ 新建会话" }), E.jsx("button", { type: "button", className: "nv-btn nv-mobile-only", onClick: K, children: "关闭" })] }), d.length > 0 && E.jsxs("select", { "aria-label": "选择工作项目", className: "nv-select", value: u, onChange: (Z) => V(Z.target.value), children: [E.jsx("option", { value: "", children: "临时会话（Scratch）" }), d.map((Z) => E.jsx("option", { value: Z.id, children: Z.label }, Z.id))] }), E.jsxs("div", { className: "nv-search-wrap", children: [E.jsx("input", { type: "search", "aria-label": "搜索会话或工作区", className: "nv-input", style: { flex: 1, minWidth: 0 }, placeholder: "搜索会话或工作区…", value: f, onChange: (Z) => fe(Z.target.value) }), f && E.jsx("button", { type: "button", "aria-label": "清空搜索", className: "nv-icon-btn", onClick: () => fe(""), children: "×" })] }), E.jsxs("div", { className: "nv-filter-bar", children: [E.jsx("button", { type: "button", className: `nv-chip-btn${m === "all" ? " is-active" : ""}`, onClick: () => ke("all"), children: "全部" }), E.jsxs("button", { type: "button", className: `nv-chip-btn${m === "starred" ? " is-active" : ""}`, onClick: () => ke("starred"), children: ["收藏 (", y.size, ")"] })] })] }), E.jsxs("div", { className: "nv-session-list", children: [C.map((Z) => {
    const le = y.has(Z.id);
    return E.jsxs("div", { className: `nv-session-item${Z.id === F ? " is-active" : ""}`, children: [E.jsxs("button", { type: "button", className: "nv-session-select", onClick: () => be(Z.id), children: [E.jsx("span", { className: "nv-session-title", children: Z.title || Z.task_preview || `会话 ${Z.id.slice(0, 8)}` }), E.jsxs("span", { className: "nv-session-meta", children: [E.jsx("span", { children: Z.workspace || "Scratch" }), E.jsx("span", { children: Z.status || "idle" })] })] }), E.jsx("button", { type: "button", "aria-label": le ? "取消收藏会话" : "收藏会话", title: le ? "取消收藏" : "收藏", className: `nv-star-btn${le ? " is-starred" : ""}`, onClick: (M) => {
      M.stopPropagation(), Ue(Z.id);
    }, children: le ? "★" : "☆" })] }, Z.id);
  }), D && E.jsx("button", { type: "button", className: "nv-btn", disabled: T, onClick: P, children: T ? "正在同步…" : "加载更多" }), C.length === 0 && E.jsx("p", { style: { padding: "12px", color: "var(--nv-ink-faint)", fontSize: "12.5px" }, children: j ? "正在同步会话列表…" : "暂无匹配会话" })] }), E.jsxs("div", { style: { padding: "8px 12px", borderTop: "1px solid var(--nv-hairline)", fontSize: "11px", color: "var(--nv-ink-faint)" }, children: ["Bridge v2 · 远程插件 ", H, " 项"] })] });
}
function W0(l) {
  if (!l) return {};
  try {
    const s = JSON.parse(l);
    return s && typeof s == "object" && !Array.isArray(s) ? s : {};
  } catch {
    return {};
  }
}
function oe(l, ...s) {
  for (const d of s) {
    const u = l[d];
    if (typeof u == "string") {
      const f = u.trim();
      if (f) return f;
    }
  }
}
function Si(l, ...s) {
  for (const d of s) {
    const u = l[d];
    if (typeof u == "number" && Number.isFinite(u)) return u;
  }
}
function no(l, s = 48) {
  const d = l.replace(/\s+/g, " ").trim();
  return d.length <= s ? d : d.slice(0, s - 1) + "…";
}
function th(l) {
  for (const s of l.split(/\r?\n/)) {
    const d = s.trim();
    if (d && !d.startsWith("#") && !d.startsWith("//")) return d;
  }
  return l.trim();
}
function mt(l) {
  const s = l.replace(/\\/g, "/").replace(/\/+$/, ""), d = s.split("/").filter(Boolean);
  return d.length <= 2 ? s : d.slice(-2).join("/");
}
function cc(l) {
  try {
    const s = new URL(l), d = s.pathname && s.pathname !== "/" ? s.pathname : "";
    return no(s.host + d, 48);
  } catch {
    return no(l, 48);
  }
}
function G0(l) {
  const s = Si(l, "start_line", "offset"), d = Si(l, "end_line"), u = Si(l, "limit");
  return s !== void 0 && d !== void 0 ? ` (L${s}-${d})` : s !== void 0 && u !== void 0 ? ` (L${s}+${u})` : s !== void 0 ? ` (L${s}+)` : "";
}
function ie(l, s, d, u) {
  const f = s ? no(s, 56) : void 0, m = u ? no(u, 64) : f ? `${l} ${f}` : l;
  return { label: l, detail: f, fullDetail: d ?? s, headline: m };
}
function Q0(l) {
  const s = W0(l.args_json), d = l.tool_name, u = oe(s, "summary");
  switch (d) {
    case "file_read":
    case "read_file": {
      const f = oe(s, "path", "file_path"), m = G0(s);
      return ie("读取文件", f ? `${mt(f)}${m}` : void 0, f ? `${f}${m}` : void 0);
    }
    case "file_write": {
      const f = oe(s, "path", "file_path");
      return ie("写入文件", f ? mt(f) : void 0, f);
    }
    case "file_patch": {
      const f = oe(s, "path", "file_path");
      return ie("修改文件", f ? mt(f) : void 0, f);
    }
    case "list_files": {
      const f = oe(s, "path", "directory"), m = oe(s, "glob", "pattern"), C = f ? mt(f) : ".";
      return ie("浏览目录", m ? `${C} (${m})` : C, f ?? ".");
    }
    case "search_text": {
      const f = oe(s, "pattern", "query", "text"), m = oe(s, "path", "directory"), C = f ? m ? `「${no(f, 28)}」· ${mt(m)}` : `「${no(f, 36)}」` : m ? mt(m) : void 0;
      return ie("搜索文本", C, f ?? m);
    }
    case "code_navigate": {
      const f = oe(s, "symbol", "query", "path", "action");
      return ie("代码导航", f ? mt(f) : void 0, f);
    }
    case "code_run": {
      const f = oe(s, "type") === "powershell" ? "运行命令" : "运行脚本";
      if (u) return ie(f, u, u, u);
      const m = oe(s, "script", "command"), C = m ? th(m) : void 0;
      return ie(f, C, m);
    }
    case "web_search": {
      const f = oe(s, "query");
      return ie("网页搜索", f, f);
    }
    case "web_fetch": {
      const f = oe(s, "url");
      return ie("抓取网页", f ? cc(f) : void 0, f);
    }
    case "web_map": {
      const f = oe(s, "url");
      return ie("扫描站点", f ? cc(f) : void 0, f);
    }
    case "web_scan": {
      const f = oe(s, "switch_tab_id"), m = s.tabs_only === !0, C = oe(s, "view"), D = s.text_only === !0 || C === "text", T = C === "ax", P = s.screenshot === !0, F = s.full_page === !0, y = [];
      m && y.push("列出标签页"), f && y.push(`标签 #${f}`), !m && T ? y.push("语义视图") : !m && D && y.push("纯文本"), P && y.push(F ? "整页截图" : "截图");
      const j = y.length > 0 ? y.join(" · ") : void 0;
      return ie("浏览网页", j, j);
    }
    case "web_execute_js": {
      if (u) return ie("页面脚本", u, u, u);
      const f = oe(s, "script", "code");
      if (f && f.trimStart().startsWith("{")) try {
        const m = JSON.parse(f);
        if (m && typeof m == "object" && typeof m.action == "string" && m.action.trim()) {
          const C = m.action.trim(), D = oe(m, "ref", "selector", "key", "text"), T = D ? `${C} ${no(D, 32)}` : C;
          return ie("页面操作", T, T);
        }
      } catch {
      }
      return ie("页面脚本", f ? th(f) : void 0, f);
    }
    case "gui_list_windows": {
      const f = oe(s, "title", "filter", "query");
      return ie("列出窗口", f, f);
    }
    case "gui_capture_window": {
      const f = oe(s, "title", "window_id", "hwnd");
      return ie("截取窗口", f, f);
    }
    case "gui_uia_snapshot": {
      const f = oe(s, "title", "window_id", "hwnd");
      return ie("读取界面树", f, f);
    }
    case "gui_ocr": {
      const f = oe(s, "title", "window_id", "hwnd");
      return ie("识别界面文字", f, f);
    }
    case "read_attachment": {
      const f = oe(s, "name", "artifact_id", "id");
      return ie("读取附件", f, f);
    }
    case "export_attachment": {
      const f = oe(s, "path", "name", "artifact_id");
      return ie("导出附件", f ? mt(f) : void 0, f);
    }
    case "read_image": {
      const f = oe(s, "path", "artifact_id", "id");
      return ie("查看图片", f ? mt(f) : void 0, f);
    }
    case "memory_get": {
      const f = oe(s, "id");
      return ie("读取记忆", f, f);
    }
    case "memory_search": {
      const f = oe(s, "query");
      return ie("检索记忆", f, f);
    }
    case "memory_write": {
      const f = oe(s, "title", "id", "action");
      return ie("更新记忆", f, f);
    }
    case "context_find": {
      const f = oe(s, "query");
      return ie("检索历史", f, f);
    }
    case "context_page": {
      const f = Si(s, "page", "offset", "before_seq");
      return ie("翻阅历史", f !== void 0 ? `#${f}` : void 0);
    }
    case "output_read": {
      const f = oe(s, "output_id", "id");
      return ie("读取归档输出", f, f);
    }
    case "credential_catalog":
      return ie("查看凭据目录");
    case "credential_request": {
      const f = oe(s, "url", "endpoint", "credential");
      return ie("发起凭据请求", f ? cc(f) : void 0, f);
    }
    case "request_read_access": {
      const f = oe(s, "path"), m = Array.isArray(s.paths) ? s.paths.filter((D) => typeof D == "string") : [], C = f ? mt(f) : m.length ? `${mt(m[0])}${m.length > 1 ? ` 等 ${m.length} 处` : ""}` : void 0;
      return ie("申请只读权限", C, f ?? m.join(", "));
    }
    case "activate_tools": {
      const f = Array.isArray(s.groups) ? s.groups.filter((C) => typeof C == "string") : [], m = f.length ? f.join(", ") : void 0;
      return ie("启用工具组", m, m);
    }
    case "update_steps": {
      const f = Array.isArray(s.steps) ? s.steps : [], m = f.find((D) => !!D && typeof D == "object" && D.status === "in_progress"), C = typeof (m == null ? void 0 : m.title) == "string" && m.title.trim() ? m.title.trim() : f.length ? `${f.length} 个阶段` : void 0;
      return ie("更新任务进度", C, C);
    }
    case "ask_user": {
      const f = oe(s, "question", "text");
      return ie("向用户提问", f, f);
    }
    case "report_task": {
      const f = oe(s, "status");
      return ie("提交任务结果", f, f);
    }
    case "subagent_run": {
      const f = oe(s, "role"), m = oe(s, "mode"), C = oe(s, "scenario"), D = f === "general" || f === "worker" || m === "writable" || m === "execute" || m === "file_write" || m === "host_execute" || C === "scoped_delivery" ? "子代理执行" : f === "explore" ? "子代理探索" : "子代理调研";
      if (u) return ie(D, u, u, `${D}：${u}`);
      const T = oe(s, "task", "prompt");
      return ie(D, T, T);
    }
    case "subagent_send": {
      if (oe(s, "envelope_id")) {
        const m = oe(s, "text", "option_id");
        return ie("答复子代理", m, m);
      }
      const f = oe(s, "text") ?? oe(s, "delegation_id");
      return ie("继续子代理", f, f);
    }
    case "subagent_wait": {
      const f = oe(s, "view"), m = oe(s, "delegation_id", "id");
      return f === "evidence" ? ie("查阅子代理证据", m, m) : f === "output" ? ie("读取子代理报告", m, m) : s.wait === !1 ? ie("查看子代理状态", m, m) : ie("等待子代理", m, m);
    }
    case "subagent_stop": {
      const f = oe(s, "delegation_id", "id");
      return ie("停止子代理", f, f);
    }
    case "subagent_status":
    case "subagent_message":
    case "subagent_report":
    case "subagent_answer": {
      const f = oe(s, "delegation_id", "id");
      return ie("协作子代理", f, f);
    }
    case "task_checkpoint": {
      const f = oe(s, "goal", "stage");
      return ie("记录任务检查点", f, f);
    }
    default: {
      if (d.startsWith("gui_")) {
        const m = u ?? oe(s, "title", "text", "key", "window_id");
        return ie("界面操作", m, m, u);
      }
      const f = u ?? oe(s, "path", "file_path", "command", "query", "url", "question");
      return ie(d, f, f, u);
    }
  }
}
function Y0({ calls: l }) {
  const [s, d] = R.useState(!1);
  if (!l.length) return null;
  const u = l.some((m) => m.state === "failed"), f = l.some((m) => m.state === "dispatch_intent" || m.state === "planned");
  return E.jsxs("div", { className: "nv-tools", children: [E.jsxs("button", { type: "button", className: "nv-tools-toggle", "aria-expanded": s, onClick: () => d((m) => !m), children: [E.jsxs("span", { children: [s ? "▾" : "▸", " 工具调用 · ", l.length, " 项"] }), f && E.jsx("span", { className: "nv-badge is-accent", children: "执行中" }), u && E.jsx("span", { className: "nv-badge is-danger", children: "有失败" })] }), s && E.jsx("ul", { className: "nv-tools-list", children: l.map((m) => {
    const C = Q0(m);
    return E.jsxs("li", { className: `nv-tool-row is-${m.state}`, children: [E.jsx("span", { className: "nv-tool-name", children: C.label }), C.detail && E.jsx("span", { className: "nv-tool-detail", title: C.fullDetail ?? C.detail, children: C.detail }), E.jsx("span", { className: "nv-tool-state", children: z0(m.state) })] }, m.id);
  }) })] });
}
function X0({ timelineRef: l, error: s, snapshot: d, loadingOlder: u, callsByMsgSeq: f, activeRunSteps: m, artifacts: C, livePreview: D, liveThinking: T, busyAction: P, answerDraft: F, onScroll: y, onLoadOlder: j, onOpenArtifact: H, onApprove: ae, onAnswerDraftChange: K, onAnswer: V }) {
  var ke, be, Ue, Z, le;
  const fe = R.useMemo(() => R0((d == null ? void 0 : d.messages) ?? [], (d == null ? void 0 : d.runs) ?? []), [d == null ? void 0 : d.messages, d == null ? void 0 : d.runs]);
  return E.jsxs("div", { ref: l, className: "nv-timeline", onScroll: y, children: [s && E.jsx("div", { role: "alert", className: "nv-error", children: s }), ((ke = d == null ? void 0 : d.history) == null ? void 0 : ke.has_more) && E.jsx("button", { type: "button", className: "nv-btn", style: { alignSelf: "center" }, disabled: u, onClick: j, children: u ? "正在加载…" : "加载更早历史消息" }), d == null ? void 0 : d.messages.map((M) => {
    const W = A0(M.content), Le = M.role === "assistant" ? B0(W) : W, O = f.get(M.id) ?? [], en = fe.get(M.id);
    return !Le && O.length === 0 && !en ? null : E.jsxs("article", { className: `nv-msg${M.role === "user" ? " is-user" : ""}`, children: [E.jsxs("div", { className: "nv-msg-role", children: [M.role === "user" ? "你" : "NOVA", M.interrupted && en !== "已中断" ? " · 已中断" : ""] }), Le && E.jsx("div", { className: "nv-msg-body", children: M.role === "user" ? Le : E.jsx(mc, { text: Le }) }), O.length > 0 && E.jsx(Y0, { calls: O }), en && E.jsx("div", { className: "nv-badge", "data-run-id": M.run, children: en })] }, M.id);
  }), m.length > 0 && E.jsxs("section", { className: "nv-steps", "aria-label": "任务进度", children: [E.jsxs("div", { className: "nv-steps-head", children: ["任务阶段 (", m.filter((M) => M.status === "done").length, "/", m.length, ")"] }), E.jsx("ol", { className: "nv-steps-list", children: m.map((M, W) => E.jsxs("li", { className: `is-${M.status}`, children: [E.jsx("span", { className: "nv-step-dot", children: M.status === "done" ? "✓" : M.status === "in_progress" ? "●" : M.status === "failed" ? "×" : "○" }), E.jsx("span", { children: M.title })] }, `${W}-${M.title}`)) })] }), C.length > 0 && E.jsxs("section", { className: "nv-artifacts", "aria-label": "工作产物", children: [E.jsxs("div", { className: "nv-steps-head", children: ["工作产物 (", C.length, ")"] }), E.jsx("div", { className: "nv-row", style: { flexWrap: "wrap" }, children: C.map((M) => E.jsxs("button", { type: "button", className: "nv-btn", onClick: () => H(M), children: ["📄 ", M.title] }, `${M.call}-${M.index}`)) })] }), (d == null ? void 0 : d.busy) && (D || T) && E.jsxs("article", { className: "nv-msg", children: [E.jsx("div", { className: "nv-msg-role", children: "NOVA · 实时生成中" }), T && E.jsxs("details", { className: "nv-thinking", open: !D, children: [E.jsx("summary", { children: "思考过程" }), E.jsx("pre", { children: T })] }), D && E.jsx("div", { className: "nv-msg-body", children: E.jsx(mc, { text: D }) })] }), (d == null ? void 0 : d.approval) && d.approval.decision == null && E.jsxs("section", { className: "nv-card is-warn nv-approval", "aria-label": "待确认审批", children: [E.jsx("strong", { children: ((be = d.approval.display) == null ? void 0 : be.title) || `请求审批：${d.approval.snapshot.tool}` }), ((Ue = d.approval.display) == null ? void 0 : Ue.why) && E.jsx("p", { style: { margin: 0 }, children: d.approval.display.why }), ((Z = d.approval.display) == null ? void 0 : Z.consequence) && E.jsxs("p", { style: { margin: 0, fontSize: "12.5px", color: "var(--nv-ink-soft)" }, children: ["影响：", d.approval.display.consequence] }), ((le = d.approval.display) == null ? void 0 : le.detail_text) && E.jsxs("details", { className: "nv-thinking", children: [E.jsx("summary", { children: d.approval.display.detail_label || "查看详情" }), E.jsx("pre", { children: d.approval.display.detail_text })] }), E.jsxs("div", { className: "nv-row", style: { flexWrap: "wrap" }, children: [E.jsx("button", { type: "button", className: "nv-btn is-primary", disabled: P, onClick: () => ae("once"), children: "仅允许本次" }), d.approval.session_grant_key && E.jsx("button", { type: "button", className: "nv-btn", disabled: P, onClick: () => ae("session"), children: "本会话允许" }), E.jsx("button", { type: "button", className: "nv-btn is-danger", disabled: P, onClick: () => ae("deny"), children: "拒绝" })] })] }), (d == null ? void 0 : d.question) && !d.question.answered && E.jsxs("section", { className: "nv-card is-warn nv-question", "aria-label": "等待回复", children: [E.jsx("strong", { children: "NOVA 提问" }), E.jsx("p", { style: { margin: 0 }, children: d.question.text }), d.question.options.length > 0 && E.jsx("div", { className: "nv-row", style: { flexWrap: "wrap" }, children: d.question.options.map((M) => E.jsx("button", { type: "button", className: "nv-btn nv-q-opt", disabled: P, onClick: () => V(M.id, M.label), children: M.label }, M.id)) }), E.jsxs("div", { className: "nv-row", children: [E.jsx("input", { className: "nv-input", style: { flex: 1 }, placeholder: "输入自定义回复…", value: F, onChange: (M) => K(M.target.value), onKeyDown: (M) => {
    M.key === "Enter" && F.trim() && (M.preventDefault(), V());
  } }), E.jsx("button", { type: "button", className: "nv-btn is-primary", disabled: P || !F.trim(), onClick: () => V(), children: "提交回复" })] })] })] });
}
class J0 {
  constructor(s = "") {
    Ne(this, "view");
    Ne(this, "depth", 1);
    Ne(this, "append", !1);
    this.query = s;
  }
  requestMore() {
    var s;
    return this.append || !((s = this.view) != null && s.has_more) || !this.view.next_cursor ? !1 : (this.append = !0, !0);
  }
  async read(s, d) {
    const u = this.append ? this.view : void 0;
    this.append = !1;
    const f = this.query ? { query: this.query } : {}, m = u ? u.includedId : !this.query && d || void 0, C = u ?? await s({ ...f, ...m ? { include_session: m } : {} }), D = this.depth + (u ? 1 : 0);
    let T = u ? this.depth : 1, P = C;
    const F = new Map(C.sessions.map((y) => [y.id, y]));
    for (; T < D && P.has_more && P.next_cursor; ) {
      P = await s({ ...f, cursor: P.next_cursor });
      for (const y of P.sessions) F.set(y.id, y);
      T++;
    }
    return this.depth = T, this.view = { ...P, includedId: m, sessions: [...F.values()] }, this.view;
  }
}
async function Z0(l, s, d) {
  const u = [...s], f = [], m = 200;
  for (let C = 0; C < u.length; C += m) {
    const D = await l({ session_ids: u.slice(C, C + m), limit: m, ...d ? { query: d } : {} });
    f.push(...D.sessions);
  }
  return f.sort((C, D) => String(D.updated_at).localeCompare(String(C.updated_at)) || String(C.id).localeCompare(String(D.id))), { sessions: f, demo: !1, features: {}, has_more: !1 };
}
function ey(l, s, d) {
  var u;
  return s && (d || l.includedId !== s || l.sessions.some((f) => f.id === s)) ? s : String(((u = l.sessions[0]) == null ? void 0 : u.id) ?? "");
}
function ny({ ctx: l }) {
  var mo, ho, oa, aa, Qn, nn, pn, Bt;
  const [s, d] = R.useState(""), [u, f] = R.useState(""), [m, C] = R.useState("all"), [D, T] = R.useState(() => Jm(l.nodeId)), [P, F] = R.useState("");
  R.useEffect(() => {
    const w = setTimeout(() => F(u.trim()), 180);
    return () => clearTimeout(w);
  }, [u]);
  const y = m === "starred" ? D : null, { bridgeTransport: j, client: H, modelsStore: ae } = R.useMemo(() => {
    const w = new C0(l), B = f0(w), $ = new Hm({ topics: ["models"], transport: w, fetchView: () => B.call("models.get_state", {}), getRevision: (J) => J.revision });
    return { bridgeTransport: w, client: B, modelsStore: $ };
  }, [l]);
  R.useEffect(() => (j.readQuerySnapshot("models.get_state").then((w) => {
    w != null && w.data && ae.seedFromCache(w.data);
  }), () => {
    ae.dispose(), j.close();
  }), [j, ae]);
  const { sessionsStore: K, pages: V } = R.useMemo(() => {
    const w = new J0(P);
    return { sessionsStore: new Hm({ topics: ["sessions.list"], transport: j, fetchView: (B, $) => {
      const J = (te) => H.call("sessions.list", te, { signal: B, background: $ });
      return y ? Z0(J, y, P) : w.read(J, ve.current);
    } }), pages: w };
  }, [j, H, P, y]);
  R.useEffect(() => (!P && !y && j.readQuerySnapshot("sessions.list").then((w) => {
    w != null && w.data && K.seedFromCache(w.data);
  }), () => K.dispose()), [j, K, P, y]);
  const fe = Km(K), ke = u.trim() !== P, be = Km(ae), Ue = ((mo = fe.view) == null ? void 0 : mo.sessions) ?? [], Z = be.view, [le, M] = R.useState(() => {
    var w, B;
    return ((B = (w = l.shell).getTheme) == null ? void 0 : B.call(w)) || "light";
  }), [W, Le] = R.useState(null), O = (W == null ? void 0 : W.session.id) === s ? W : null, en = !!(s && !O), [kn, An] = R.useState(""), [Dt, Ke] = R.useState(""), [I, ne] = R.useState([]), [ee, ze] = R.useState(""), ce = u0(s, { storageKey: O0(l.nodeId) }), jn = ce.text, ot = ce.images, [ht, g] = R.useReducer(j0, {}), [z, Y] = R.useState(() => /* @__PURE__ */ new Set()), [Q, Se] = R.useState(() => /* @__PURE__ */ new Set()), ge = R.useRef(Q);
  ge.current = Q;
  const [Fe, U] = R.useState(!1), [se, Tn] = R.useState(!1), [to, Me] = R.useState(""), [Kn, Ye] = R.useState(!1), [Ie, En] = R.useState(!1), [Kt, at] = R.useState(""), [ro, Wt] = R.useState(null), [Gt, xr] = R.useState(null), [oo, Fr] = R.useState(!1), [Ya, Wn] = R.useState(""), ve = R.useRef(s);
  ve.current = s;
  const sn = R.useRef(O);
  sn.current = O;
  const ao = R.useRef(0), Qt = R.useRef(0), Nt = R.useRef(null), Yt = R.useRef(null), Xt = R.useRef(!1), ta = R.useRef(null), so = R.useRef(!0), wn = ce.captureTarget(), Fi = z.has(wn), Xa = Q.has(wn), Dr = s && ((ho = O == null ? void 0 : O.question) != null && ho.id) ? Zm(s, O.question.id) : "", io = Dr ? ht[Dr] ?? "" : "", Di = R.useMemo(() => D0().navEntries({ surface: "remote" }), []);
  R.useEffect(() => {
    T(Jm(l.nodeId));
  }, [l.nodeId]), R.useEffect(() => {
    var w, B, $, J;
    return M(((B = (w = l.shell).getTheme) == null ? void 0 : B.call(w)) || "light"), (J = ($ = l.shell).onThemeChange) == null ? void 0 : J.call($, (te) => M(te));
  }, [l.shell]), R.useEffect(() => {
    let w = !0;
    return l.transport.get("/projects", { background: !0 }).then((B) => {
      w && Array.isArray(B == null ? void 0 : B.items) && ne(B.items);
    }).catch(() => {
    }), () => {
      w = !1;
    };
  }, [l.transport]), R.useEffect(() => {
    if (P || y || ke || !fe.view) return;
    const w = ey(fe.view, s, fe.fromCache);
    w !== s && (s && (Le(null), An(""), Ke("")), d(w));
  }, [P, y, ke, s, fe.view, fe.fromCache]);
  const Gn = R.useCallback(async (w) => {
    var $, J;
    if (!w) {
      Le(null);
      return;
    }
    const B = ++ao.current;
    try {
      const te = await H.call("sessions.snapshot", { session: w });
      ve.current === w && ao.current === B && (sn.current = te, Le(te), An((($ = te.live) == null ? void 0 : $.text) || ""), Ke(((J = te.live) == null ? void 0 : J.thinking) || ""), Me(""));
    } catch (te) {
      ve.current === w && ao.current === B && Me(te instanceof Error ? te.message : String(te));
    }
  }, [H]), st = R.useCallback(async (w) => {
    if (!w) return;
    if (Xt.current = !0, Yt.current) {
      await Yt.current;
      return;
    }
    const B = (async () => {
      var $, J;
      for (; Xt.current; ) {
        Xt.current = !1;
        const te = ve.current;
        if (!te) return;
        const he = sn.current;
        if (!he || he.session.id !== te) {
          await Gn(te);
          continue;
        }
        try {
          const He = await H.call("sessions.sync", { session: te, cursor: he.cursor });
          if (ve.current !== te) return;
          if ("reset" in He && He.reset) {
            await Gn(te);
            continue;
          }
          const de = a0(he, He);
          sn.current = de, Le(de), An((($ = de.live) == null ? void 0 : $.text) || ""), Ke(((J = de.live) == null ? void 0 : J.thinking) || ""), He.has_more && (Xt.current = !0);
        } catch {
          await Gn(te);
        }
      }
    })().finally(() => {
      Yt.current = null;
    });
    Yt.current = B, await B;
  }, [H, Gn]);
  R.useEffect(() => {
    ao.current += 1, Qt.current += 1, En(!1), Wt(null), xr(null), Fr(!1), Wn(""), Tn(!1), so.current = !0, Me(""), An(""), Ke(""), Le((w) => (w == null ? void 0 : w.session.id) === s ? w : null), s && Gn(s);
  }, [s, Gn]), R.useEffect(() => {
    const w = ta.current;
    w && so.current && (w.scrollTop = w.scrollHeight);
  }, [O == null ? void 0 : O.messages.length, (oa = O == null ? void 0 : O.approval) == null ? void 0 : oa.id, (aa = O == null ? void 0 : O.question) == null ? void 0 : aa.id, kn]), R.useEffect(() => j.subscribe({ onEvent(w) {
    const B = ve.current;
    B && w.topic === `session.${B}` && st(B);
  }, async onResync() {
    await K.refresh({ background: !0 }).catch(() => null);
    const w = ve.current;
    w && await Gn(w);
  } }), [j, K, st, Gn]), R.useEffect(() => {
    var $;
    if (($ = Nt.current) == null || $.close(), Nt.current = null, !s) return;
    const w = s, B = l.transport.openStream(`/sessions/${encodeURIComponent(w)}/live`, { mode: "snapshot", channelKey: `live:${w}`, onMessage(J) {
      var te, he;
      if (!(typeof J != "string" || ve.current !== w)) try {
        const He = JSON.parse(J);
        typeof ((te = He.live) == null ? void 0 : te.text) == "string" && An(He.live.text), typeof ((he = He.live) == null ? void 0 : he.thinking) == "string" && Ke(He.live.thinking);
        const de = He.runtime, Ge = sn.current, Pr = Array.isArray(de == null ? void 0 : de.pending_approvals) && de.pending_approvals.length > 0, Zt = !!(de != null && de.question);
        ((de == null ? void 0 : de.phase) === "approval" || (de == null ? void 0 : de.phase) === "question" || Pr !== !!(Ge != null && Ge.approval) || Zt !== !!(Ge != null && Ge.question) || (de == null ? void 0 : de.status) === "running" && !(Ge != null && Ge.busy) || de != null && de.status && (de == null ? void 0 : de.status) !== "running" && (Ge != null && Ge.busy)) && st(w);
      } catch {
      }
    } });
    return Nt.current = B, B.open(), () => {
      B.close(), Nt.current === B && (Nt.current = null);
    };
  }, [l.transport, s, st]);
  const Ni = (w) => {
    T((B) => {
      const $ = new Set(B);
      return $.has(w) ? $.delete(w) : $.add(w), P0(l.nodeId, $), $;
    });
  }, Nr = async () => {
    U(!0), Me("");
    try {
      if (ee) {
        const w = await l.transport.post("/sessions", { request_id: _i(), project_id: ee });
        await K.refresh(), w != null && w.id && d(w.id);
      } else {
        const w = await H.call("sessions.create", { workspace: "" }, { idempotencyKey: _i() });
        await K.refresh(), d(w.session.id), Le(w);
      }
      Ye(!1);
    } catch (w) {
      Me(w instanceof Error ? w.message : String(w));
    } finally {
      U(!1);
    }
  }, _n = () => {
    !s || !O || (at(O.session.title || ""), En(!0));
  }, gt = async () => {
    const w = s;
    if (w) {
      U(!0), Me("");
      try {
        const B = await H.call("sessions.rename", { session: w, title: Kt.trim() });
        ve.current === w && (sn.current = B, Le(B), En(!1)), await K.refresh();
      } catch (B) {
        ve.current === w && Me(B instanceof Error ? B.message : String(B));
      } finally {
        U(!1);
      }
    }
  }, Sn = async () => {
    var B;
    const w = s;
    if (!(!w || !O || O.busy || !await l.shell.confirm({ title: "删除会话", message: `确认删除会话「${O.session.title || O.session.task_preview || "未命名"}」（${w}）？此操作不可撤销。`, confirmLabel: "删除", danger: !0 }) || ve.current !== w || ((B = sn.current) == null ? void 0 : B.session.id) !== w || sn.current.busy)) {
      U(!0), Me("");
      try {
        await H.call("sessions.delete", { session: w }), ce.clear(w), g({ type: "clear_session", sessionId: w }), ve.current === w && (d(""), sn.current = null, Le(null)), await K.refresh();
      } catch ($) {
        ve.current === w && Me($ instanceof Error ? $.message : String($));
      } finally {
        U(!1);
      }
    }
  }, Ai = async () => {
    var $, J;
    const w = s, B = ($ = O == null ? void 0 : O.history) == null ? void 0 : $.before;
    if (!(!w || !((J = O == null ? void 0 : O.history) != null && J.has_more) || B == null)) {
      Tn(!0);
      try {
        const te = await H.call("sessions.history", { session: w, before: B, limit: 40 });
        Le((he) => {
          if (!he || he.session.id !== w || ve.current !== w) return he;
          const He = { ...oh(he, te, !0), history: te.history };
          return sn.current = He, He;
        });
      } catch (te) {
        ve.current === w && Me(te instanceof Error ? te.message : String(te));
      } finally {
        ve.current === w && Tn(!1);
      }
    }
  }, Bi = async (w) => {
    if (!w || w.length === 0) return;
    const B = ce.captureTarget(), $ = Array.from(w);
    Y((J) => eh(J, B)), Me("");
    try {
      const J = [];
      for (const te of $) {
        const he = await l.transport.uploadResumable(te, { endpoint: "/upload", chunkedBase: "/upload/chunked" });
        J.push(M0(he));
      }
      ce.addImages(J, B);
    } catch (J) {
      Me(J instanceof Error ? J.message : String(J));
    } finally {
      Y((J) => nh(J, B));
    }
  }, Pi = async () => {
    var J, te;
    if (en || ve.current !== s) return;
    const w = ce.captureTarget(), B = T0({ sessionId: s, target: w, rawText: ce.text, uploads: ce.images, idempotencyKey: _i(), revision: ce.revision });
    if (!B || ge.current.has(w)) return;
    const $ = eh(ge.current, w);
    ge.current = $, Se($), Me("");
    try {
      let he = B.sessionId;
      if (!he) {
        const de = await H.call("sessions.create", { workspace: "" }, { idempotencyKey: `${B.idempotencyKey}-create` });
        he = de.session.id, ce.move(he, B.target), ve.current === "" && (ve.current = he, sn.current = de, d(he), Le(de)), await K.refresh();
      }
      const He = ((J = sn.current) == null ? void 0 : J.session.id) === he && ((te = sn.current) != null && te.busy) ? "queue" : "send";
      B.uploads.length > 0 ? await l.transport.post(`/sessions/${encodeURIComponent(he)}/runs`, { request_id: B.idempotencyKey, text: B.trimmedText, mode: He, upload_ids: B.uploads.map((de) => de.upload_id) }) : await H.call("sessions.send", { session: he, text: B.trimmedText, mode: He, attachments: [] }, { idempotencyKey: B.idempotencyKey }), ce.sent(B.rawText, [...B.uploadKeys], B.target, B.revision), ve.current === he && (so.current = !0, await st(he));
    } catch (he) {
      Me(he instanceof Error ? he.message : String(he));
    } finally {
      const he = nh(ge.current, B.target);
      ge.current = he, Se(he);
    }
  }, uo = async (w) => {
    var J;
    const B = s, $ = (J = O == null ? void 0 : O.approval) == null ? void 0 : J.id;
    if (!(!B || !$)) {
      U(!0), Me("");
      try {
        await H.call("sessions.approve", { session: B, id: $, decision: w }), ve.current === B && await st(B);
      } catch (te) {
        ve.current === B && Me(te instanceof Error ? te.message : String(te));
      } finally {
        U(!1);
      }
    }
  }, lo = async (w, B) => {
    var de;
    const $ = s, J = (de = O == null ? void 0 : O.question) == null ? void 0 : de.id;
    if (!$ || !J) return;
    const te = Zm($, J), he = ht[te] ?? "", He = B ?? he.trim();
    if (!(!w && !He)) {
      U(!0), Me("");
      try {
        await H.call("sessions.answer", { session: $, id: J, ...w ? { option_id: w, text: He } : { text: He } }, { idempotencyKey: _i() }), g({ type: "submitted", key: te, text: he }), ve.current === $ && await st($);
      } catch (Ge) {
        ve.current === $ && Me(Ge instanceof Error ? Ge.message : String(Ge));
      } finally {
        U(!1);
      }
    }
  }, co = async (w, B) => {
    const $ = s;
    if (!(!$ || !w)) try {
      const J = await H.call("sessions.select_model", { session: $, profile: w, ...B !== void 0 ? { effort: B } : {} });
      ve.current === $ && (sn.current = J, Le(J));
    } catch (J) {
      ve.current === $ && Me(J instanceof Error ? J.message : String(J));
    }
  }, At = async (w) => {
    const B = s;
    if (B) try {
      const $ = await H.call("sessions.select_approval_mode", { session: B, mode: w });
      ve.current === B && (sn.current = $, Le($));
    } catch ($) {
      ve.current === B && Me($ instanceof Error ? $.message : String($));
    }
  }, fo = async (w) => {
    const B = s;
    if (B) try {
      await H.call("sessions.select_subagent_mode", { session: B, mode: w }), ve.current === B && await st(B);
    } catch ($) {
      ve.current === B && Me($ instanceof Error ? $.message : String($));
    }
  }, Ar = async (w) => {
    const B = ++Qt.current;
    Wt(w), xr(null), Wn(""), Fr(!0);
    try {
      const $ = await H.call("sessions.artifact_preview", { session: w.session, call: w.call, index: w.index });
      Qt.current === B && ve.current === w.session && xr($);
    } catch ($) {
      Qt.current === B && ve.current === w.session && Wn($ instanceof Error ? $.message : String($));
    } finally {
      Qt.current === B && Fr(!1);
    }
  }, Ja = async () => {
    const w = s;
    if (w) try {
      await H.call("sessions.stop", { session: w }), ve.current === w && await st(w);
    } catch (B) {
      ve.current === w && Me(B instanceof Error ? B.message : String(B));
    }
  }, ra = R.useMemo(() => {
    const w = (Z == null ? void 0 : Z.profiles) ?? [], B = Z == null ? void 0 : Z.session_pool;
    if (Array.isArray(B) && B.length > 0) {
      const $ = new Set(B), J = w.filter((te) => $.has(te.id));
      if (J.length > 0) return J;
    }
    return w;
  }, [Z]), po = ((Qn = O == null ? void 0 : O.model_selection) == null ? void 0 : Qn.profile) || (Z == null ? void 0 : Z.default_profile) || "", Jt = R.useMemo(() => ra.find((w) => w.id === po), [ra, po]), Br = ((nn = Jt == null ? void 0 : Jt.reasoning) == null ? void 0 : nn.options) ?? [], zi = R.useMemo(() => {
    const w = /* @__PURE__ */ new Map();
    for (const B of (O == null ? void 0 : O.calls) ?? []) {
      if (B.message_seq == null) continue;
      const $ = w.get(B.message_seq);
      $ ? $.push(B) : w.set(B.message_seq, [B]);
    }
    return w;
  }, [O == null ? void 0 : O.calls]), Za = R.useMemo(() => O ? N0(O.session.id, O.calls) : [], [O]), es = R.useMemo(() => {
    const w = O == null ? void 0 : O.run_steps;
    if (!w) return [];
    const B = O == null ? void 0 : O.runs.at(-1);
    return B ? w[B.id] ?? [] : [];
  }, [O == null ? void 0 : O.run_steps, O == null ? void 0 : O.runs]), ns = (((pn = O == null ? void 0 : O.subagents) == null ? void 0 : pn.children) ?? []).filter((w) => w.active).length;
  return E.jsx(m0, { pluginId: "nova-remote", children: E.jsxs("div", { className: "nv-shell", "data-nova-remote-root": "", "data-theme": le, children: [E.jsx(K0, { mobileMenuOpen: Kn, busyAction: Fe, projects: I, selectedProjectId: ee, search: u, filterMode: m, sessions: Ue, selectedId: s, starredIds: D, sessionsLoading: ke || fe.status === "loading", hasMore: !!((Bt = fe.view) != null && Bt.has_more && fe.view.next_cursor), refreshing: ke || fe.refreshing || fe.fromCache, onLoadMore: () => {
    V.requestMore() && K.refresh();
  }, remotePluginCount: Di.length, onCreateSession: () => void Nr(), onCloseMobileMenu: () => Ye(!1), onSelectProjectId: ze, onSearchChange: f, onFilterModeChange: C, onSelectSession: (w) => {
    d(w), Ye(!1);
  }, onToggleStar: Ni }), E.jsxs("main", { className: "nv-main", children: [E.jsx(H0, { selectedId: (O == null ? void 0 : O.session.id) ?? "", snapshot: O, renaming: !!(O && Ie), renameDraft: Kt, busyAction: Fe, activeSubagentCount: ns, modelOptions: ra, activeProfileId: po, activeProfileMeta: Jt, effortOptions: Br, onToggleMobileMenu: () => Ye((w) => !w), onRenameDraftChange: at, onStartRename: _n, onCancelRename: () => En(!1), onSubmitRename: () => void gt(), onSelectModel: (w, B) => void co(w, B), onSelectApprovalMode: (w) => void At(w), onSelectSubagentMode: (w) => void fo(w), onDeleteSession: () => void Sn() }), E.jsx(X0, { timelineRef: ta, error: to, snapshot: O, loadingOlder: se, callsByMsgSeq: zi, activeRunSteps: es, artifacts: Za, livePreview: O ? kn : "", liveThinking: O ? Dt : "", busyAction: Fe, answerDraft: io, onScroll: () => {
    const w = ta.current;
    w && (so.current = w.scrollHeight - w.scrollTop - w.clientHeight < 48);
  }, onLoadOlder: () => void Ai(), onOpenArtifact: (w) => void Ar(w), onApprove: (w) => void uo(w), onAnswerDraftChange: (w) => {
    Dr && g({ type: "set", key: Dr, value: w });
  }, onAnswer: (w, B) => void lo(w, B) }), en ? E.jsx("div", { className: "nv-row", role: "status", children: to ? E.jsx("button", { type: "button", className: "nv-btn", onClick: () => void Gn(s), children: "重新加载会话" }) : "正在加载会话…" }) : E.jsx(V0, { prompt: jn, stagedUploads: ot, busy: !!(O != null && O.busy), uploading: Fi, sending: Xa, onPromptChange: (w) => ce.setText(w), onRemoveUpload: (w) => ce.removeImage(w), onFileUpload: (w) => void Bi(w), onStop: () => void Ja(), onSend: () => void Pi() })] }), E.jsx(q0, { previewRef: O ? ro : null, previewData: Gt, previewLoading: oo, previewError: Ya, onClose: () => Wt(null) })] }) });
}
const ty = ".nl-workload-mount[data-workload-id=nova]{--nv-bg: #faf5ee;--nv-panel: #ffffff;--nv-well: #f3ece2;--nv-ink: #1e222b;--nv-ink-soft: #5b606b;--nv-ink-faint: #848996;--nv-hairline: rgba(30, 34, 43, .12);--nv-accent: #d14012;--nv-accent-soft: rgba(209, 64, 18, .12);--nv-on-accent: #ffffff;--nv-danger: #c62828;--nv-ok: #1b7f4d;--nv-radius: 10px;display:flex;flex-direction:column;flex:1 1 auto;height:100%;min-height:0;color:var(--nv-ink);background:var(--nv-bg);font-family:system-ui,-apple-system,Segoe UI,PingFang SC,Microsoft YaHei,sans-serif;font-size:14px;line-height:1.55;box-sizing:border-box;overflow:hidden}.nl-workload-mount[data-workload-id=nova] [data-nova-remote-root][data-theme=dark]{--nv-bg: #141312;--nv-panel: #1d1b19;--nv-well: #262320;--nv-ink: #f2ece4;--nv-ink-soft: #b8b0a5;--nv-ink-faint: #877f75;--nv-hairline: rgba(242, 236, 228, .14);--nv-accent: #f06536;--nv-accent-soft: rgba(240, 101, 54, .18);--nv-on-accent: #ffffff;--nv-danger: #ef6b6b;--nv-ok: #3cc17b}.nl-workload-mount[data-workload-id=nova] *,.nl-workload-mount[data-workload-id=nova] *:before,.nl-workload-mount[data-workload-id=nova] *:after{box-sizing:border-box}.nl-workload-mount[data-workload-id=nova] .nv-shell{position:relative;display:flex;flex:1 1 auto;min-height:0;height:100%;width:100%;background:var(--nv-bg);color:var(--nv-ink);overflow:hidden}.nl-workload-mount[data-workload-id=nova] .nv-sidebar{width:276px;flex:0 0 276px;display:flex;flex-direction:column;border-right:1px solid var(--nv-hairline);background:var(--nv-panel);min-height:0}.nl-workload-mount[data-workload-id=nova] .nv-sidebar-head{padding:12px;border-bottom:1px solid var(--nv-hairline);display:flex;flex-direction:column;gap:8px}.nl-workload-mount[data-workload-id=nova] .nv-row{display:flex;align-items:center;gap:8px}.nl-workload-mount[data-workload-id=nova] .nv-search-wrap{display:flex;align-items:center;gap:4px}.nl-workload-mount[data-workload-id=nova] .nv-icon-btn{border:1px solid var(--nv-hairline);border-radius:6px;background:var(--nv-well);color:var(--nv-ink-soft);width:28px;height:28px;cursor:pointer;flex-shrink:0}.nl-workload-mount[data-workload-id=nova] .nv-filter-bar{display:flex;gap:6px}.nl-workload-mount[data-workload-id=nova] .nv-chip-btn{flex:1;border:1px solid var(--nv-hairline);border-radius:999px;background:transparent;color:var(--nv-ink-soft);font:inherit;font-size:12px;padding:3px 8px;cursor:pointer}.nl-workload-mount[data-workload-id=nova] .nv-chip-btn.is-active{background:var(--nv-accent-soft);border-color:var(--nv-accent);color:var(--nv-ink);font-weight:500}.nl-workload-mount[data-workload-id=nova] .nv-session-list{flex:1 1 auto;overflow-y:auto;padding:8px;display:flex;flex-direction:column;gap:4px}.nl-workload-mount[data-workload-id=nova] .nv-session-item{width:100%;border:1px solid transparent;background:transparent;color:var(--nv-ink);border-radius:8px;display:flex;align-items:center;gap:4px;padding:2px 4px}.nl-workload-mount[data-workload-id=nova] .nv-session-item:hover{background:var(--nv-well)}.nl-workload-mount[data-workload-id=nova] .nv-session-item.is-active{background:var(--nv-accent-soft);border-color:var(--nv-accent)}.nl-workload-mount[data-workload-id=nova] .nv-session-select{flex:1 1 auto;min-width:0;text-align:left;border:0;background:transparent;color:inherit;padding:6px;cursor:pointer;display:flex;flex-direction:column;gap:2px}.nl-workload-mount[data-workload-id=nova] .nv-star-btn{border:0;background:transparent;color:var(--nv-ink-faint);cursor:pointer;padding:4px 6px;font-size:14px;line-height:1;border-radius:6px}.nl-workload-mount[data-workload-id=nova] .nv-star-btn.is-starred{color:var(--nv-accent)}.nl-workload-mount[data-workload-id=nova] .nv-session-title{font-weight:500;font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.nl-workload-mount[data-workload-id=nova] .nv-session-meta{font-size:11px;color:var(--nv-ink-faint);display:flex;justify-content:space-between;gap:6px}.nl-workload-mount[data-workload-id=nova] .nv-main{flex:1 1 auto;min-width:0;min-height:0;display:flex;flex-direction:column;background:var(--nv-bg)}.nl-workload-mount[data-workload-id=nova] .nv-header{padding:10px 16px;border-bottom:1px solid var(--nv-hairline);background:var(--nv-panel);display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px}.nl-workload-mount[data-workload-id=nova] .nv-header-title{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.nl-workload-mount[data-workload-id=nova] .nv-rename-form{display:flex;align-items:center;gap:6px;flex:1 1 auto;max-width:420px}.nl-workload-mount[data-workload-id=nova] .nv-rename-form .nv-input{flex:1 1 auto;min-width:120px}.nl-workload-mount[data-workload-id=nova] .nv-timeline{flex:1 1 auto;min-height:0;overflow-y:auto;padding:16px;display:flex;flex-direction:column;gap:12px}.nl-workload-mount[data-workload-id=nova] .nv-msg{max-width:820px;border-radius:var(--nv-radius);padding:10px 14px;border:1px solid var(--nv-hairline);background:var(--nv-panel);word-break:break-word}.nl-workload-mount[data-workload-id=nova] .nv-msg.is-user{align-self:flex-end;background:var(--nv-well);white-space:pre-wrap}.nl-workload-mount[data-workload-id=nova] .nv-msg-role{font-size:11px;font-weight:600;color:var(--nv-ink-faint);margin-bottom:4px}.nl-workload-mount[data-workload-id=nova] .nv-md{display:flex;flex-direction:column;gap:8px}.nl-workload-mount[data-workload-id=nova] .nv-md-p{margin:0}.nl-workload-mount[data-workload-id=nova] .nv-md-h1,.nl-workload-mount[data-workload-id=nova] .nv-md-h2,.nl-workload-mount[data-workload-id=nova] .nv-md-h3,.nl-workload-mount[data-workload-id=nova] .nv-md-h4{margin:4px 0 0;line-height:1.35}.nl-workload-mount[data-workload-id=nova] .nv-md-h1{font-size:1.2em}.nl-workload-mount[data-workload-id=nova] .nv-md-h2{font-size:1.1em}.nl-workload-mount[data-workload-id=nova] .nv-md-h3{font-size:1.03em}.nl-workload-mount[data-workload-id=nova] .nv-md-code{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:.9em;background:var(--nv-well);padding:1px 5px;border-radius:4px}.nl-workload-mount[data-workload-id=nova] .nv-md-pre-wrap{border:1px solid var(--nv-hairline);border-radius:8px;overflow:hidden;background:var(--nv-well)}.nl-workload-mount[data-workload-id=nova] .nv-md-pre-head{display:flex;align-items:center;justify-content:space-between;padding:4px 10px;font-size:11px;color:var(--nv-ink-faint);border-bottom:1px solid var(--nv-hairline)}.nl-workload-mount[data-workload-id=nova] .nv-md-copy{border:1px solid var(--nv-hairline);background:var(--nv-panel);color:var(--nv-ink-soft);border-radius:5px;font-size:11px;padding:1px 7px;cursor:pointer}.nl-workload-mount[data-workload-id=nova] .nv-md-pre{margin:0;padding:10px 12px;overflow-x:auto;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12.5px;line-height:1.5}.nl-workload-mount[data-workload-id=nova] .nv-md-quote{margin:0;padding:4px 12px;border-left:3px solid var(--nv-accent);color:var(--nv-ink-soft);background:var(--nv-well);border-radius:0 6px 6px 0}.nl-workload-mount[data-workload-id=nova] .nv-md-quote p{margin:2px 0}.nl-workload-mount[data-workload-id=nova] .nv-md-list{margin:0;padding-left:20px;display:flex;flex-direction:column;gap:3px}.nl-workload-mount[data-workload-id=nova] .nv-md-link{color:var(--nv-accent);text-decoration:underline}.nl-workload-mount[data-workload-id=nova] .nv-md-hr{border:0;border-top:1px solid var(--nv-hairline);margin:4px 0}.nl-workload-mount[data-workload-id=nova] .nv-md-table-wrap{overflow-x:auto}.nl-workload-mount[data-workload-id=nova] .nv-md-table{border-collapse:collapse;font-size:12.5px;width:100%}.nl-workload-mount[data-workload-id=nova] .nv-md-table th,.nl-workload-mount[data-workload-id=nova] .nv-md-table td{border:1px solid var(--nv-hairline);padding:5px 8px;text-align:left}.nl-workload-mount[data-workload-id=nova] .nv-md-table th{background:var(--nv-well)}.nl-workload-mount[data-workload-id=nova] .nv-tools{margin-top:8px;border-top:1px solid var(--nv-hairline);padding-top:6px}.nl-workload-mount[data-workload-id=nova] .nv-tools-toggle{border:0;background:transparent;color:var(--nv-ink-soft);font:inherit;font-size:12px;padding:2px 0;cursor:pointer;display:inline-flex;align-items:center;gap:6px}.nl-workload-mount[data-workload-id=nova] .nv-tools-list{list-style:none;margin:6px 0 0;padding:0;display:flex;flex-direction:column;gap:4px}.nl-workload-mount[data-workload-id=nova] .nv-tool-row{display:flex;align-items:center;gap:8px;font-size:12px;padding:4px 8px;border-radius:6px;background:var(--nv-well)}.nl-workload-mount[data-workload-id=nova] .nv-tool-name{font-weight:500;flex-shrink:0}.nl-workload-mount[data-workload-id=nova] .nv-tool-detail{color:var(--nv-ink-soft);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1 1 auto;min-width:0;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:11.5px}.nl-workload-mount[data-workload-id=nova] .nv-tool-state{font-size:11px;color:var(--nv-ink-faint);flex-shrink:0}.nl-workload-mount[data-workload-id=nova] .nv-tool-row.is-failed .nv-tool-state{color:var(--nv-danger)}.nl-workload-mount[data-workload-id=nova] .nv-steps,.nl-workload-mount[data-workload-id=nova] .nv-artifacts{max-width:820px;border-radius:var(--nv-radius);border:1px solid var(--nv-hairline);background:var(--nv-panel);padding:10px 12px}.nl-workload-mount[data-workload-id=nova] .nv-steps-head{font-size:12px;font-weight:600;color:var(--nv-ink-soft);margin-bottom:6px}.nl-workload-mount[data-workload-id=nova] .nv-steps-list{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:4px;font-size:12.5px}.nl-workload-mount[data-workload-id=nova] .nv-steps-list li{display:flex;gap:6px;align-items:baseline}.nl-workload-mount[data-workload-id=nova] .nv-steps-list li.is-done{color:var(--nv-ink-soft)}.nl-workload-mount[data-workload-id=nova] .nv-steps-list li.is-in_progress{color:var(--nv-accent);font-weight:500}.nl-workload-mount[data-workload-id=nova] .nv-steps-list li.is-failed{color:var(--nv-danger)}.nl-workload-mount[data-workload-id=nova] .nv-thinking{margin:4px 0 6px;padding:6px 10px;border-radius:8px;border:1px solid var(--nv-hairline);background:var(--nv-well);font-size:12px}.nl-workload-mount[data-workload-id=nova] .nv-thinking summary{cursor:pointer;color:var(--nv-ink-soft)}.nl-workload-mount[data-workload-id=nova] .nv-thinking pre{margin:6px 0 0;max-height:180px;overflow:auto;white-space:pre-wrap;word-break:break-word;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:11.5px}.nl-workload-mount[data-workload-id=nova] .nv-card{max-width:820px;border-radius:var(--nv-radius);border:1px solid var(--nv-hairline);background:var(--nv-panel);padding:12px 14px;display:flex;flex-direction:column;gap:8px}.nl-workload-mount[data-workload-id=nova] .nv-card.is-warn{border-color:var(--nv-accent);background:var(--nv-accent-soft)}.nl-workload-mount[data-workload-id=nova] .nv-composer{padding:12px 16px;border-top:1px solid var(--nv-hairline);background:var(--nv-panel);display:flex;flex-direction:column;gap:8px}.nl-workload-mount[data-workload-id=nova] .nv-input,.nl-workload-mount[data-workload-id=nova] .nv-select,.nl-workload-mount[data-workload-id=nova] .nv-textarea{border:1px solid var(--nv-hairline);border-radius:8px;background:var(--nv-bg);color:var(--nv-ink);font:inherit;padding:6px 10px}.nl-workload-mount[data-workload-id=nova] .nv-textarea{width:100%;min-height:54px;max-height:180px;resize:vertical}.nl-workload-mount[data-workload-id=nova] .nv-btn{border:1px solid var(--nv-hairline);border-radius:8px;background:var(--nv-well);color:var(--nv-ink);font:inherit;font-size:12.5px;padding:5px 11px;cursor:pointer}.nl-workload-mount[data-workload-id=nova] .nv-btn:disabled{opacity:.5;cursor:not-allowed}.nl-workload-mount[data-workload-id=nova] .nv-btn.is-primary{background:var(--nv-accent);border-color:var(--nv-accent);color:var(--nv-on-accent)}.nl-workload-mount[data-workload-id=nova] .nv-btn.is-danger{border-color:var(--nv-danger);color:var(--nv-danger)}.nl-workload-mount[data-workload-id=nova] .nv-badge{display:inline-flex;align-items:center;gap:4px;padding:2px 7px;border-radius:999px;font-size:11px;background:var(--nv-well);color:var(--nv-ink-soft)}.nl-workload-mount[data-workload-id=nova] .nv-badge.is-accent{background:var(--nv-accent-soft);color:var(--nv-accent)}.nl-workload-mount[data-workload-id=nova] .nv-badge.is-danger{color:var(--nv-danger)}.nl-workload-mount[data-workload-id=nova] .nv-chip-x{border:0;background:transparent;color:inherit;cursor:pointer;padding:0 2px;font-size:13px;line-height:1}.nl-workload-mount[data-workload-id=nova] .nv-error{padding:8px 12px;border-radius:8px;border:1px solid var(--nv-danger);color:var(--nv-danger);background:#c6282814;font-size:12.5px}.nl-workload-mount[data-workload-id=nova] .nv-modal-backdrop{position:absolute;top:0;right:0;bottom:0;left:0;background:#00000073;display:flex;align-items:center;justify-content:center;padding:16px;z-index:40}.nl-workload-mount[data-workload-id=nova] .nv-modal{width:min(760px,100%);max-height:85%;background:var(--nv-panel);border:1px solid var(--nv-hairline);border-radius:12px;display:flex;flex-direction:column;overflow:hidden}.nl-workload-mount[data-workload-id=nova] .nv-modal-head{padding:10px 14px;border-bottom:1px solid var(--nv-hairline);display:flex;align-items:center;justify-content:space-between;gap:8px}.nl-workload-mount[data-workload-id=nova] .nv-modal-body{padding:14px;overflow:auto;flex:1 1 auto}.nl-workload-mount[data-workload-id=nova] .nv-mobile-only{display:none}@media(max-width:780px){.nl-workload-mount[data-workload-id=nova] .nv-mobile-only{display:inline-flex}.nl-workload-mount[data-workload-id=nova] .nv-sidebar{position:absolute;inset:0 auto 0 0;z-index:20;transform:translate(-100%);transition:transform .18s ease}.nl-workload-mount[data-workload-id=nova] .nv-sidebar.is-open{transform:translate(0)}}";
let rh = !1;
function ry() {
  if (rh || typeof document > "u") return;
  rh = !0;
  const l = document.createElement("style");
  l.dataset.workload = "nova", l.textContent = ty, document.head.append(l);
}
const oy = { mount(l, s) {
  var u;
  ry(), l.dataset.workloadId || (l.dataset.workloadId = ((u = s.workload) == null ? void 0 : u.id) || "nova");
  const d = n0.createRoot(l);
  return d.render(E.jsx(ny, { ctx: s })), () => {
    d.unmount();
  };
} }, sy = oy.mount;
export {
  oy as default,
  sy as mount,
  oy as plugin
};
