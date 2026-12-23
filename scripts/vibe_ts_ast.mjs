#!/usr/bin/env node
/**
 * vibe_ts_ast.mjs — Compiler-Grade TS/JS/JSX/TSX AST & Symbol Extractor.
 *
 * Dual-engine architecture (zero required npm dependencies, Node 18+/24 ESM):
 *   1. Official TypeScript Compiler API (`typescript`) if resolvable from
 *      target root, cwd, NODE_PATH, or global node_modules.
 *   2. Built-in zero-dependency TS/JS/JSX state-machine lexer + scope-stack
 *      AST parser (handles comments, strings, arbitrarily nested template
 *      literals, regex literals, JSX/TSX with generics, decorators, classes,
 *      interfaces, types, enums, React FC/memo/forwardRef, re-exports, and
 *      per-symbol call extraction).
 *
 * Modes:
 *   Batch stdin:  node vibe_ts_ast.mjs --batch
 *                 stdin JSON:  {"root": "...", "files": ["abs/a.ts", ...]}
 *                 stdout JSON: {"parser": "typescript"|"node-lexer", "files": {...}}
 *   CLI files:    node vibe_ts_ast.mjs [--root DIR] [--lexer] [--pretty] file1.tsx ...
 */

import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { createRequire } from 'node:module';

const JSX_EXTS = new Set(['.tsx', '.jsx']);
const MAX_SIG_ARGS = 44;
const MAX_SIG_RET = 22;
const MAX_HERITAGE = 44;
const MAX_CALLS_PER_SYM = 60;
const MAX_NON_EXPORT_CONSTS = 8;

const CALL_SKIP_KEYWORDS = new Set([
  'if', 'else', 'for', 'while', 'do', 'switch', 'case', 'catch', 'with',
  'return', 'throw', 'typeof', 'void', 'delete', 'await', 'yield', 'new',
  'function', 'class', 'async', 'import', 'export', 'super',
  'try', 'finally', 'break', 'continue', 'debugger', 'in', 'of', 'instanceof',
]);

const HOC_CALLEES = new Set([
  'memo', 'forwardRef', 'lazy', 'observer', 'styled', 'createContext',
]);

const REACT_FC_RE = /\b(?:React\.)?(?:FC|VFC|FunctionComponent|ForwardRefExoticComponent|MemoExoticComponent|NamedExoticComponent)\b/;

function truncate(text, maxLen) {
  const clean = String(text || '').replace(/\s+/g, ' ').trim();
  if (clean.length <= maxLen) return clean;
  return clean.slice(0, Math.max(1, maxLen - 3)) + '...';
}

function isJsxFile(filePath) {
  return JSX_EXTS.has(path.extname(filePath).toLowerCase());
}

function isUpperStart(name) {
  return Boolean(name && name.length > 0 && name[0] >= 'A' && name[0] <= 'Z');
}

function formatSignature(rawArgs, rawRet) {
  let cleanArgs = String(rawArgs || '').replace(/\s+/g, ' ').trim();
  if (cleanArgs && !cleanArgs.startsWith('(')) {
    cleanArgs = `(${cleanArgs})`;
  }
  let args = cleanArgs;
  if (args.length > MAX_SIG_ARGS) {
    if (args.startsWith('(') && args.endsWith(')')) {
      args = args.slice(0, Math.max(2, MAX_SIG_ARGS - 4)).trimEnd() + '...)';
    } else {
      args = truncate(args, MAX_SIG_ARGS);
    }
  }
  const ret = rawRet ? truncate(rawRet, MAX_SIG_RET) : '';
  return args + (ret ? `->${ret}` : '');
}

// ---------------------------------------------------------------------------
// Dual-Engine Resolver: Try Official TypeScript Compiler First
// ---------------------------------------------------------------------------

function resolveTypeScript(rootDir, forceLexer) {
  if (forceLexer || process.env.VIBE_TS_PARSER === 'lexer') {
    return null;
  }

  const candidateDirs = [];
  const seenDirs = new Set();

  function addAncestors(startDir) {
    if (!startDir) return;
    let cur = path.resolve(startDir);
    while (cur && !seenDirs.has(cur)) {
      seenDirs.add(cur);
      candidateDirs.push(cur);
      const parent = path.dirname(cur);
      if (parent === cur) break;
      cur = parent;
    }
  }

  addAncestors(rootDir);
  addAncestors(process.cwd());

  if (process.env.NODE_PATH) {
    for (const p of process.env.NODE_PATH.split(path.delimiter)) {
      if (p) addAncestors(p);
    }
  }
  if (process.env.APPDATA) {
    const npmGlobal = path.join(process.env.APPDATA, 'npm', 'node_modules');
    if (!seenDirs.has(npmGlobal)) {
      seenDirs.add(npmGlobal);
      candidateDirs.push(npmGlobal);
    }
  }
  const execDir = path.dirname(process.execPath);
  for (const g of [
    path.join(execDir, 'node_modules'),
    path.resolve(execDir, '..', 'lib', 'node_modules'),
  ]) {
    if (!seenDirs.has(g)) {
      seenDirs.add(g);
      candidateDirs.push(g);
    }
  }

  for (const dir of candidateDirs) {
    try {
      const req = createRequire(path.join(dir, '__vibe_ts_probe__.js'));
      const resolved = req.resolve('typescript');
      const ts = req(resolved);
      if (ts && typeof ts.createSourceFile === 'function') {
        return ts;
      }
    } catch {
      // Continue searching upward / fallback
    }
  }
  return null;
}

// ---------------------------------------------------------------------------
// Engine 1: Official TypeScript Compiler AST Parser
// ---------------------------------------------------------------------------

function parseWithTypeScript(ts, filePath, source) {
  const ext = path.extname(filePath).toLowerCase();
  let scriptKind = ts.ScriptKind.TS;
  if (ext === '.tsx') scriptKind = ts.ScriptKind.TSX;
  else if (ext === '.jsx') scriptKind = ts.ScriptKind.JSX;
  else if (ext === '.js' || ext === '.mjs' || ext === '.cjs') scriptKind = ts.ScriptKind.JS;

  const sf = ts.createSourceFile(filePath, source, ts.ScriptTarget.Latest, true, scriptKind);
  const jsx = isJsxFile(filePath);
  const symbols = [];
  const imports = [];
  const seenImports = new Set();
  const calls = {};
  const deferredExports = new Set();

  function addImport(spec) {
    if (spec && !seenImports.has(spec)) {
      seenImports.add(spec);
      imports.push(spec);
    }
  }

  function lineOf(pos) {
    return sf.getLineAndCharacterOfPosition(pos).line + 1;
  }

  function startLine(node) {
    return lineOf(node.getStart(sf, false));
  }

  function endLine(node) {
    const endPos = Math.max(node.getStart(sf, false), node.getEnd() - 1);
    return lineOf(endPos);
  }

  function getModifiers(node) {
    if (typeof ts.canHaveModifiers === 'function' && ts.canHaveModifiers(node)) {
      return ts.getModifiers(node) || [];
    }
    return node.modifiers || [];
  }

  function hasModifier(node, kind) {
    return getModifiers(node).some((m) => m.kind === kind);
  }

  function propNameText(nameNode) {
    if (!nameNode) return '';
    if (ts.isIdentifier(nameNode) || ts.isPrivateIdentifier?.(nameNode)) return nameNode.text;
    if (ts.isStringLiteral(nameNode) || ts.isNumericLiteral(nameNode)) return nameNode.text;
    return nameNode.getText(sf).trim();
  }

  function formatTsParams(params) {
    if (!params || params.length === 0) return '()';
    const parts = params.map((p) => p.getText(sf).replace(/\s+/g, ' ').trim());
    return `(${parts.join(', ')})`;
  }

  function formatTsSig(fnLike) {
    const args = formatTsParams(fnLike.parameters);
    const ret = fnLike.type ? fnLike.type.getText(sf) : '';
    return formatSignature(args, ret);
  }

  function unwrapExpr(expr) {
    let cur = expr;
    while (cur) {
      if (ts.isParenthesizedExpression(cur)) {
        cur = cur.expression;
      } else if (ts.isAsExpression(cur) || ts.isTypeAssertionExpression?.(cur) || ts.isSatisfiesExpression?.(cur)) {
        cur = cur.expression;
      } else {
        break;
      }
    }
    return cur;
  }

  function isHocCall(callExpr) {
    const callee = callExpr.expression;
    if (ts.isIdentifier(callee)) {
      return HOC_CALLEES.has(callee.text);
    }
    if (ts.isPropertyAccessExpression(callee)) {
      const prop = callee.name.text;
      if (HOC_CALLEES.has(prop)) return true;
      if (ts.isIdentifier(callee.expression) && callee.expression.text === 'styled') return true;
    }
    if (ts.isCallExpression(callee)) {
      return isHocCall(callee);
    }
    return false;
  }

  function findInnerFnInCall(callExpr) {
    if (!callExpr || !ts.isCallExpression(callExpr)) return null;
    for (const arg of callExpr.arguments || []) {
      const inner = unwrapExpr(arg);
      if (!inner) continue;
      if (ts.isArrowFunction(inner) || ts.isFunctionExpression(inner)) {
        return inner;
      }
      if (ts.isCallExpression(inner) && isHocCall(inner)) {
        const nested = findInnerFnInCall(inner);
        if (nested) return nested;
      }
    }
    return null;
  }

  function collectCalls(node) {
    const found = [];
    const seen = new Set();

    function visit(n) {
      if (!n || found.length >= MAX_CALLS_PER_SYM) return;
      if (ts.isCallExpression(n)) {
        const expr = n.expression;
        let calleeName = '';
        if (ts.isIdentifier(expr)) {
          calleeName = expr.text;
        } else if (ts.isPropertyAccessExpression(expr)) {
          const prop = expr.name.text;
          if (expr.expression.kind === ts.SyntaxKind.ThisKeyword) {
            calleeName = `this.${prop}`;
          } else if (ts.isIdentifier(expr.expression)) {
            calleeName = `${expr.expression.text}.${prop}`;
          } else {
            calleeName = prop;
          }
        }
        if (calleeName && !CALL_SKIP_KEYWORDS.has(calleeName) && !seen.has(calleeName)) {
          seen.add(calleeName);
          found.push(calleeName);
        }
      } else if (ts.isNewExpression(n)) {
        const expr = n.expression;
        if (ts.isIdentifier(expr) && !seen.has(expr.text)) {
          seen.add(expr.text);
          found.push(expr.text);
        }
      }
      ts.forEachChild(n, visit);
    }

    if (node) visit(node);
    return found;
  }

  // Pass 1: Collect dynamic imports & require() anywhere in file
  function walkImports(n) {
    if (!n) return;
    if (ts.isImportDeclaration(n) && n.moduleSpecifier && ts.isStringLiteral(n.moduleSpecifier)) {
      addImport(n.moduleSpecifier.text);
    } else if (ts.isExportDeclaration(n) && n.moduleSpecifier && ts.isStringLiteral(n.moduleSpecifier)) {
      addImport(n.moduleSpecifier.text);
    } else if (ts.isCallExpression(n) && n.arguments.length >= 1) {
      const arg0 = n.arguments[0];
      const isStr = ts.isStringLiteral(arg0) || ts.isNoSubstitutionTemplateLiteral(arg0);
      if (isStr) {
        if (n.expression.kind === ts.SyntaxKind.ImportKeyword) {
          addImport(arg0.text);
        } else if (ts.isIdentifier(n.expression) && n.expression.text === 'require') {
          addImport(arg0.text);
        }
      }
    }
    ts.forEachChild(n, walkImports);
  }
  walkImports(sf);

  // Pass 2: Top-level declarations
  let nonExportConsts = 0;

  for (const stmt of sf.statements) {
    if (ts.isExportAssignment(stmt)) {
      const expr = unwrapExpr(stmt.expression);
      if (expr && ts.isIdentifier(expr)) {
        deferredExports.add(expr.text);
      } else if (expr && (ts.isArrowFunction(expr) || ts.isFunctionExpression(expr))) {
        const isAsync = hasModifier(expr, ts.SyntaxKind.AsyncKeyword);
        symbols.push({
          kind: isAsync ? 'async fn' : 'fn',
          name: 'default',
          start: startLine(stmt),
          end: endLine(stmt),
          sig: formatTsSig(expr),
          exported: true,
        });
        const c = collectCalls(expr.body);
        if (c.length) calls.default = c;
      } else if (expr && ts.isCallExpression(expr) && isHocCall(expr)) {
        const inner = findInnerFnInCall(expr);
        symbols.push({
          kind: 'component',
          name: 'default',
          start: startLine(stmt),
          end: endLine(stmt),
          sig: inner ? formatTsSig(inner) : '',
          exported: true,
        });
        const c = collectCalls(inner ? inner.body : expr);
        if (c.length) calls.default = c;
      }
      continue;
    }

    if (ts.isExportDeclaration(stmt) && !stmt.moduleSpecifier && stmt.exportClause && ts.isNamedExports(stmt.exportClause)) {
      for (const el of stmt.exportClause.elements) {
        deferredExports.add((el.propertyName || el.name).text);
      }
      continue;
    }

    const exported = hasModifier(stmt, ts.SyntaxKind.ExportKeyword);

    if (ts.isFunctionDeclaration(stmt)) {
      const name = stmt.name ? stmt.name.text : 'default';
      const isAsync = hasModifier(stmt, ts.SyntaxKind.AsyncKeyword);
      const kind = jsx && isUpperStart(name) ? 'component' : (isAsync ? 'async fn' : 'fn');
      symbols.push({
        kind,
        name,
        start: startLine(stmt),
        end: endLine(stmt),
        sig: formatTsSig(stmt),
        exported,
      });
      if (stmt.body) {
        const c = collectCalls(stmt.body);
        if (c.length) calls[name] = c;
      }
      continue;
    }

    if (ts.isClassDeclaration(stmt)) {
      const name = stmt.name ? stmt.name.text : 'default';
      let heritage = '';
      if (stmt.heritageClauses && stmt.heritageClauses.length > 0) {
        const extNames = [];
        const implNames = [];
        for (const hc of stmt.heritageClauses) {
          const texts = hc.types.map((t) => t.getText(sf).replace(/\s+/g, ' ').trim());
          if (hc.token === ts.SyntaxKind.ExtendsKeyword) extNames.push(...texts);
          else if (hc.token === ts.SyntaxKind.ImplementsKeyword) implNames.push(...texts);
        }
        const parts = [];
        if (extNames.length) parts.push(extNames.join(', '));
        if (implNames.length) parts.push(`implements ${implNames.join(', ')}`);
        if (parts.length) heritage = `(${truncate(parts.join(' '), MAX_HERITAGE)})`;
      }

      const methods = [];
      for (const member of stmt.members) {
        if (ts.isConstructorDeclaration(member)) {
          methods.push({
            kind: 'method',
            name: 'constructor',
            start: startLine(member),
            end: endLine(member),
            sig: formatTsSig(member),
            exported: true,
          });
          if (member.body) {
            const c = collectCalls(member.body);
            if (c.length) calls[`${name}.constructor`] = c;
          }
        } else if (
          ts.isMethodDeclaration(member) ||
          ts.isGetAccessorDeclaration(member) ||
          ts.isSetAccessorDeclaration(member)
        ) {
          const mname = propNameText(member.name);
          if (!mname) continue;
          const isPriv = hasModifier(member, ts.SyntaxKind.PrivateKeyword) || mname.startsWith('_') || mname.startsWith('#');
          methods.push({
            kind: 'method',
            name: mname,
            start: startLine(member),
            end: endLine(member),
            sig: formatTsSig(member),
            exported: !isPriv,
          });
          if (member.body) {
            const c = collectCalls(member.body);
            if (c.length) calls[`${name}.${mname}`] = c;
          }
        } else if (ts.isPropertyDeclaration(member) && member.initializer) {
          const init = unwrapExpr(member.initializer);
          if (init && (ts.isArrowFunction(init) || ts.isFunctionExpression(init))) {
            const mname = propNameText(member.name);
            if (!mname) continue;
            const isPriv = hasModifier(member, ts.SyntaxKind.PrivateKeyword) || mname.startsWith('_') || mname.startsWith('#');
            methods.push({
              kind: 'method',
              name: mname,
              start: startLine(member),
              end: endLine(member),
              sig: formatTsSig(init),
              exported: !isPriv,
            });
            const c = collectCalls(init.body);
            if (c.length) calls[`${name}.${mname}`] = c;
          }
        }
      }

      symbols.push({
        kind: 'class',
        name,
        start: startLine(stmt),
        end: endLine(stmt),
        sig: heritage,
        exported,
        methods,
      });
      continue;
    }

    if (ts.isInterfaceDeclaration(stmt)) {
      let sig = '';
      if (stmt.heritageClauses && stmt.heritageClauses.length) {
        const exts = stmt.heritageClauses.flatMap((hc) =>
          hc.types.map((t) => t.getText(sf).replace(/\s+/g, ' ').trim())
        );
        if (exts.length) sig = `(${truncate(exts.join(', '), MAX_HERITAGE)})`;
      }
      symbols.push({
        kind: 'interface',
        name: stmt.name.text,
        start: startLine(stmt),
        end: endLine(stmt),
        sig,
        exported,
      });
      continue;
    }

    if (ts.isTypeAliasDeclaration(stmt)) {
      symbols.push({
        kind: 'type',
        name: stmt.name.text,
        start: startLine(stmt),
        end: endLine(stmt),
        sig: '',
        exported,
      });
      continue;
    }

    if (ts.isEnumDeclaration(stmt)) {
      symbols.push({
        kind: 'enum',
        name: stmt.name.text,
        start: startLine(stmt),
        end: endLine(stmt),
        sig: '',
        exported,
      });
      continue;
    }

    if (ts.isVariableStatement(stmt)) {
      const stmtStart = startLine(stmt);
      const decls = stmt.declarationList.declarations;
      for (const decl of decls) {
        if (!ts.isIdentifier(decl.name)) continue;
        const name = decl.name.text;
        const typeText = decl.type ? decl.type.getText(sf) : '';
        const init = decl.initializer ? unwrapExpr(decl.initializer) : null;
        const sLine = decls.length === 1 ? stmtStart : startLine(decl);
        const eLine = decls.length === 1 ? endLine(stmt) : endLine(decl);

        if (init && (ts.isArrowFunction(init) || ts.isFunctionExpression(init))) {
          const isAsync = hasModifier(init, ts.SyntaxKind.AsyncKeyword);
          const isComp = (jsx && isUpperStart(name)) || REACT_FC_RE.test(typeText);
          const kind = isComp ? 'component' : (isAsync ? 'async fn' : 'fn');
          symbols.push({
            kind,
            name,
            start: sLine,
            end: eLine,
            sig: formatTsSig(init),
            exported,
          });
          const c = collectCalls(init.body);
          if (c.length) calls[name] = c;
        } else if (init && ts.isCallExpression(init) && isHocCall(init)) {
          const inner = findInnerFnInCall(init);
          const isComp = isUpperStart(name) || REACT_FC_RE.test(typeText) || jsx;
          symbols.push({
            kind: isComp ? 'component' : 'fn',
            name,
            start: sLine,
            end: eLine,
            sig: inner ? formatTsSig(inner) : '',
            exported,
          });
          const c = collectCalls(inner ? inner.body : init);
          if (c.length) calls[name] = c;
        } else if (exported || nonExportConsts < MAX_NON_EXPORT_CONSTS) {
          if (!exported) nonExportConsts += 1;
          symbols.push({
            kind: 'const',
            name,
            start: sLine,
            end: eLine,
            sig: '',
            exported,
          });
        }
      }
      continue;
    }
  }

  if (deferredExports.size > 0) {
    for (const sym of symbols) {
      if (deferredExports.has(sym.name)) {
        sym.exported = true;
      }
    }
  }

  return { symbols, imports, calls };
}

// ---------------------------------------------------------------------------
// Engine 2: Zero-Dependency Compiler-Grade State-Machine Lexer + AST Parser
// ---------------------------------------------------------------------------

const REGEX_PRECEDING_KEYWORDS = new Set([
  'return', 'throw', 'case', 'in', 'of', 'typeof', 'void', 'delete',
  'new', 'yield', 'await', 'else', 'do', 'export', 'default', 'extends',
]);

const REGEX_PRECEDING_PUNCTS = new Set([
  '(', '[', '{', ',', ';', ':', '?', '=', '=>', '!', '&', '|', '^', '~',
  '+', '-', '*', '/', '%', '<', '>', '&&', '||', '??', '==', '!=', '===',
  '!==', '<=', '>=', '+=', '-=', '*=', '/=', '%=', '&&=', '||=', '??=',
  '...', '?.',
]);

function isIdentStart(ch) {
  if (!ch) return false;
  const c = ch.charCodeAt(0);
  return (c >= 65 && c <= 90) || (c >= 97 && c <= 122) || c === 95 || c === 36 || c > 127;
}

function isIdentPart(ch) {
  if (!ch) return false;
  const c = ch.charCodeAt(0);
  return (
    (c >= 65 && c <= 90) ||
    (c >= 97 && c <= 122) ||
    (c >= 48 && c <= 57) ||
    c === 95 ||
    c === 36 ||
    c > 127
  );
}

function canStartRegexOrJsx(prevTok) {
  if (!prevTok) return true;
  if (prevTok.type === 'punct') {
    return REGEX_PRECEDING_PUNCTS.has(prevTok.value);
  }
  if (prevTok.type === 'ident') {
    return REGEX_PRECEDING_KEYWORDS.has(prevTok.value);
  }
  if (prevTok.type === 'template_head' || prevTok.type === 'template_middle') {
    return true;
  }
  return false;
}

/**
 * Look ahead from a `<` at `pos` in a JSX/TSX file to determine whether it
 * opens a JSX element/fragment or a TypeScript generic / `<` operator.
 */
function looksLikeJsxStart(src, pos) {
  const n = src.length;
  let i = pos + 1;
  if (i >= n) return false;

  // JSX Fragment: <>
  if (src[i] === '>') return true;

  // Must start with valid tag identifier
  if (!isIdentStart(src[i])) return false;

  const identStart = i;
  while (i < n && isIdentPart(src[i])) i++;
  // Allow dotted JSX component names like <Foo.Bar
  while (i < n && src[i] === '.' && i + 1 < n && isIdentStart(src[i + 1])) {
    i++;
    while (i < n && isIdentPart(src[i])) i++;
  }
  const hasDot = src.slice(identStart, i).includes('.');

  // Skip spaces/tabs on same line
  let j = i;
  while (j < n && (src[j] === ' ' || src[j] === '\t')) j++;
  if (j >= n) return false;

  const ch = src[j];

  // TS generic arrow/params in TSX: <T,> or <T extends Foo> or <T = Default>
  if (ch === ',' || ch === '=') return false;
  if (src.startsWith('extends', j) && !isIdentPart(src[j + 7])) return false;

  // JSX tag with TS generic type arguments: <Table<Row> ...>
  // Never valid as a TS generic parameter list, so always JSX!
  if (ch === '<') return true;

  // Self-closing tag: <Comp/> or <Comp />
  if (ch === '/' && src[j + 1] === '>') return true;

  // Simple opening tag: <Comp> — disambiguate from TS type `<T>(x: T) => T`
  if (ch === '>') {
    if (hasDot) return true;
    let k = j + 1;
    while (k < n && (src[k] === ' ' || src[k] === '\t')) k++;
    if (k < n && src[k] === '(') {
      // Check if `(params) [: ret] =>` follows (TS generic call signature)
      let depth = 0;
      const limit = Math.min(n, k + 400);
      for (let p = k; p < limit; p++) {
        const c = src[p];
        if (c === '(') depth++;
        else if (c === ')') {
          depth--;
          if (depth === 0) {
            let q = p + 1;
            while (q < limit && /\s/.test(src[q])) q++;
            if (src.startsWith('=>', q)) return false;
            if (src[q] === ':') {
              // Scan return type briefly for => before newline/;
              let r = q + 1;
              let b = 0;
              while (r < limit && src[r] !== ';' && src[r] !== '\n') {
                if (src[r] === '(' || src[r] === '{' || src[r] === '<' || src[r] === '[') b++;
                else if (src[r] === ')' || src[r] === '}' || src[r] === '>' || src[r] === ']') b = Math.max(0, b - 1);
                if (b === 0 && src.startsWith('=>', r)) return false;
                r++;
              }
            }
            break;
          }
        }
      }
    }
    return true;
  }

  // Opening tag with attributes or newline: <Comp prop=... or <Comp\n
  if (ch === '\n' || ch === '\r' || isIdentStart(ch) || ch === '{') {
    return true;
  }

  return false;
}

/**
 * State-machine tokenizer for JS/TS/JSX/TSX.
 * Guarantees comments, strings, nested template literals, regexes, and JSX
 * text NEVER produce false identifier/keyword tokens while preserving exact
 * 1-indexed line numbers and extracting JS expressions inside JSX `{...}`.
 */
function tokenize(source, isJsx) {
  const tokens = [];
  const n = source.length;
  let i = 0;
  let line = 1;
  let prevTok = null;

  // Stack of active modes:
  //   { kind: 'template', braceDepth: 0 }
  //   { kind: 'jsx_tag', genericDepth: 0 }
  //   { kind: 'jsx_text' }
  //   { kind: 'jsx_expr', braceDepth: 0, returnTo: 'jsx_tag' | 'jsx_text' }
  const modeStack = [];

  function topMode() {
    return modeStack.length > 0 ? modeStack[modeStack.length - 1] : null;
  }

  function pushTok(type, value, startLine, endLine) {
    const tok = { type, value, line: startLine, endLine: endLine || startLine };
    tokens.push(tok);
    prevTok = tok;
    return tok;
  }

  function readString(quote) {
    const startLine = line;
    i++; // opening quote
    let val = '';
    while (i < n) {
      const ch = source[i];
      if (ch === '\\') {
        if (i + 1 < n) {
          if (source[i + 1] === '\n') line++;
          else if (source[i + 1] === '\r') {
            line++;
            if (source[i + 2] === '\n') i++;
          }
          val += source[i + 1];
          i += 2;
          continue;
        }
        i++;
        break;
      }
      if (ch === quote) {
        i++;
        break;
      }
      if (ch === '\n') {
        line++;
        i++;
        break; // Unterminated single-line string safety
      }
      if (ch === '\r') {
        line++;
        i += source[i + 1] === '\n' ? 2 : 1;
        break;
      }
      val += ch;
      i++;
    }
    pushTok('string', val, startLine, line);
  }

  function readTemplateChunk(isStart) {
    const startLine = line;
    let val = '';
    while (i < n) {
      const ch = source[i];
      if (ch === '\\') {
        if (i + 1 < n) {
          if (source[i + 1] === '\n') line++;
          else if (source[i + 1] === '\r') {
            line++;
            if (source[i + 2] === '\n') i++;
          }
          val += source[i + 1];
          i += 2;
          continue;
        }
        i++;
        break;
      }
      if (ch === '`') {
        i++;
        pushTok(isStart ? 'template' : 'template_tail', val, startLine, line);
        return;
      }
      if (ch === '$' && source[i + 1] === '{') {
        i += 2;
        pushTok(isStart ? 'template_head' : 'template_middle', val, startLine, line);
        modeStack.push({ kind: 'template', braceDepth: 0 });
        return;
      }
      if (ch === '\n') line++;
      else if (ch === '\r') {
        line++;
        if (source[i + 1] === '\n') i++;
      }
      val += ch;
      i++;
    }
    pushTok(isStart ? 'template' : 'template_tail', val, startLine, line);
  }

  function tryReadRegex() {
    const startPos = i;
    const startLine = line;
    let j = i + 1;
    let inClass = false;
    while (j < n) {
      const ch = source[j];
      if (ch === '\n' || ch === '\r') return false;
      if (ch === '\\') {
        j += 2;
        continue;
      }
      if (ch === '[') {
        inClass = true;
        j++;
        continue;
      }
      if (ch === ']') {
        inClass = false;
        j++;
        continue;
      }
      if (ch === '/' && !inClass) {
        j++;
        while (j < n && /[a-zA-Z]/.test(source[j])) j++;
        i = j;
        pushTok('regex', source.slice(startPos, j), startLine, line);
        return true;
      }
      j++;
    }
    return false;
  }

  function skipGenericInJsxTag() {
    // Assumes source[i] === '<' inside a JSX tag name, e.g. <Table<Row<T>>
    let depth = 0;
    while (i < n) {
      const ch = source[i];
      if (ch === '\n') {
        line++;
        i++;
        continue;
      }
      if (ch === '"' || ch === "'") {
        readString(ch);
        tokens.pop(); // don't pollute token stream with internal generic string
        continue;
      }
      if (ch === '=' && source[i + 1] === '>') {
        i += 2;
        continue;
      }
      if (ch === '<') depth++;
      else if (ch === '>') {
        depth--;
        i++;
        if (depth <= 0) return;
        continue;
      }
      if (ch === ';' || ch === '{' && depth === 0) return;
      i++;
    }
  }

  while (i < n) {
    const mode = topMode();

    // --- Mode: JSX Text (between > and < or {) ---
    if (mode && mode.kind === 'jsx_text') {
      const ch = source[i];
      if (ch === '{') {
        i++;
        modeStack.push({ kind: 'jsx_expr', braceDepth: 0, returnTo: 'jsx_text' });
        prevTok = null;
        continue;
      }
      if (ch === '<') {
        if (source[i + 1] === '/') {
          // Closing JSX tag: </Tag> or </>
          i += 2;
          while (i < n && source[i] !== '>') {
            if (source[i] === '\n') line++;
            i++;
          }
          if (i < n && source[i] === '>') i++;
          modeStack.pop(); // pop jsx_text
          prevTok = { type: 'jsx_close', value: '>', line, endLine: line };
          continue;
        }
        // Nested opening JSX tag
        i++;
        modeStack.push({ kind: 'jsx_tag', afterName: false });
        // Consume tag name & optional <Generic>
        if (source[i] !== '>') {
          while (i < n && (isIdentPart(source[i]) || source[i] === '.' || source[i] === '-' || source[i] === ':')) i++;
          if (source[i] === '<') skipGenericInJsxTag();
        }
        continue;
      }
      if (ch === '\n') line++;
      else if (ch === '\r') {
        line++;
        if (source[i + 1] === '\n') i++;
      }
      i++;
      continue;
    }

    // --- Mode: JSX Opening Tag (<Tag prop="a" prop2={expr} /> or >) ---
    if (mode && mode.kind === 'jsx_tag') {
      const ch = source[i];
      if (ch === ' ' || ch === '\t') {
        i++;
        continue;
      }
      if (ch === '\n') {
        line++;
        i++;
        continue;
      }
      if (ch === '\r') {
        line++;
        i += source[i + 1] === '\n' ? 2 : 1;
        continue;
      }
      if (ch === '/' && source[i + 1] === '/') {
        i += 2;
        while (i < n && source[i] !== '\n' && source[i] !== '\r') i++;
        continue;
      }
      if (ch === '/' && source[i + 1] === '*') {
        i += 2;
        while (i < n && !(source[i] === '*' && source[i + 1] === '/')) {
          if (source[i] === '\n') line++;
          i++;
        }
        if (i < n) i += 2;
        continue;
      }
      if (ch === '/' && source[i + 1] === '>') {
        // Self-closing tag
        i += 2;
        modeStack.pop();
        prevTok = { type: 'jsx_close', value: '/>', line, endLine: line };
        continue;
      }
      if (ch === '>') {
        // Transition from opening tag to JSX children text
        i++;
        modeStack[modeStack.length - 1] = { kind: 'jsx_text' };
        continue;
      }
      if (ch === '{') {
        i++;
        modeStack.push({ kind: 'jsx_expr', braceDepth: 0, returnTo: 'jsx_tag' });
        prevTok = null;
        continue;
      }
      if (ch === '"' || ch === "'") {
        // String attribute value (don't pollute JS token stream)
        const q = ch;
        i++;
        while (i < n && source[i] !== q) {
          if (source[i] === '\\' && i + 1 < n) {
            if (source[i + 1] === '\n') line++;
            i += 2;
            continue;
          }
          if (source[i] === '\n') line++;
          i++;
        }
        if (i < n && source[i] === q) i++;
        continue;
      }
      if (ch === ';') {
        // Safety bailout on malformed tag
        modeStack.pop();
        continue;
      }
      i++;
      continue;
    }

    // --- Normal JS/TS Mode (including inside template `${...}` and JSX `{...}`) ---
    const ch = source[i];

    // Whitespace
    if (ch === ' ' || ch === '\t' || ch === '\f' || ch === '\v' || ch === '\uFEFF') {
      i++;
      continue;
    }
    if (ch === '\n') {
      line++;
      i++;
      continue;
    }
    if (ch === '\r') {
      line++;
      i += source[i + 1] === '\n' ? 2 : 1;
      continue;
    }

    // Hashbang on line 1
    if (ch === '#' && i === 0 && source[1] === '!') {
      while (i < n && source[i] !== '\n' && source[i] !== '\r') i++;
      continue;
    }

    // Line comment
    if (ch === '/' && source[i + 1] === '/') {
      i += 2;
      while (i < n && source[i] !== '\n' && source[i] !== '\r') i++;
      continue;
    }

    // Block comment
    if (ch === '/' && source[i + 1] === '*') {
      i += 2;
      while (i < n && !(source[i] === '*' && source[i + 1] === '/')) {
        if (source[i] === '\n') line++;
        else if (source[i] === '\r') {
          line++;
          if (source[i + 1] === '\n') i++;
        }
        i++;
      }
      if (i < n) i += 2;
      continue;
    }

    // String literals
    if (ch === "'" || ch === '"') {
      readString(ch);
      continue;
    }

    // Template literal start
    if (ch === '`') {
      i++;
      readTemplateChunk(true);
      continue;
    }

    // Braces: track template `${...}` and JSX `{...}` nesting
    if (ch === '{') {
      if (mode && (mode.kind === 'template' || mode.kind === 'jsx_expr')) {
        mode.braceDepth++;
      }
      pushTok('punct', '{', line);
      i++;
      continue;
    }

    if (ch === '}') {
      if (mode && mode.kind === 'template' && mode.braceDepth === 0) {
        modeStack.pop();
        i++;
        readTemplateChunk(false);
        continue;
      }
      if (mode && mode.kind === 'jsx_expr' && mode.braceDepth === 0) {
        modeStack.pop();
        pushTok('jsx_sep', '}', line);
        i++;
        continue;
      }
      if (mode && (mode.kind === 'template' || mode.kind === 'jsx_expr')) {
        mode.braceDepth--;
      }
      pushTok('punct', '}', line);
      i++;
      continue;
    }

    // JSX start check in .tsx / .jsx files
    if (isJsx && ch === '<' && canStartRegexOrJsx(prevTok) && looksLikeJsxStart(source, i)) {
      pushTok('jsx', '<>', line); // placeholder expression token so ASI/expressions see a value
      i++;
      modeStack.push({ kind: 'jsx_tag' });
      if (source[i] !== '>') {
        while (i < n && (isIdentPart(source[i]) || source[i] === '.' || source[i] === '-' || source[i] === ':')) i++;
        if (source[i] === '<') skipGenericInJsxTag();
      }
      continue;
    }

    // Regex literal check
    if (ch === '/' && canStartRegexOrJsx(prevTok)) {
      if (tryReadRegex()) continue;
    }

    // Numbers
    if ((ch >= '0' && ch <= '9') || (ch === '.' && source[i + 1] >= '0' && source[i + 1] <= '9')) {
      const start = i;
      const startLine = line;
      while (i < n && /[0-9a-fA-FxXoObBn_.]/.test(source[i])) {
        if ((source[i] === 'e' || source[i] === 'E') && (source[i + 1] === '+' || source[i + 1] === '-')) {
          i += 2;
          continue;
        }
        i++;
      }
      pushTok('number', source.slice(start, i), startLine);
      continue;
    }

    // Private class identifier #foo or regular identifier
    if (isIdentStart(ch) || (ch === '#' && isIdentStart(source[i + 1]))) {
      const start = i;
      const startLine = line;
      i++;
      while (i < n && isIdentPart(source[i])) i++;
      pushTok('ident', source.slice(start, i), startLine);
      continue;
    }

    // Multi-character punctuators (deliberately keep `>` separate from `>>` for TS nested generics!)
    const s3 = source.slice(i, i + 3);
    if (s3 === '===' || s3 === '!==' || s3 === '...' || s3 === '&&=' || s3 === '||=' || s3 === '??=') {
      pushTok('punct', s3, line);
      i += 3;
      continue;
    }
    const s2 = source.slice(i, i + 2);
    if (
      s2 === '=>' || s2 === '==' || s2 === '!=' || s2 === '<=' || s2 === '>=' ||
      s2 === '&&' || s2 === '||' || s2 === '??' || s2 === '++' || s2 === '--' ||
      s2 === '+=' || s2 === '-=' || s2 === '*=' || s2 === '/=' || s2 === '%=' ||
      s2 === '?.' || s2 === '**'
    ) {
      pushTok('punct', s2, line);
      i += 2;
      continue;
    }

    // Single-character punctuator
    pushTok('punct', ch, line);
    i++;
  }

  return tokens;
}

// ---------------------------------------------------------------------------
// Scope-Stack Token Parser
// ---------------------------------------------------------------------------

const CONT_PREV_PUNCTS = new Set([
  '=', ',', ':', '?', '|', '&', '||', '&&', '??', '+', '-', '*', '/', '%',
  '.', '?.', '=>', '(', '{', '[', '<', '...', '!', '==', '!=', '===', '!==',
  '<=', '>=', '+=', '-=', '*=', '/=',
]);

const CONT_PREV_KEYWORDS = new Set([
  'extends', 'implements', 'return', 'throw', 'typeof', 'keyof', 'in', 'of',
  'as', 'satisfies', 'new', 'await', 'yield', 'export', 'default', 'readonly',
  'infer', 'is',
]);

const CONT_NEXT_PUNCTS = new Set([
  '|', '&', '||', '&&', '??', '?', ':', '.', '?.', '=>', ')', '}', ']', '>', ',', ';',
]);

const CONT_NEXT_KEYWORDS = new Set([
  'extends', 'implements', 'as', 'satisfies', 'in', 'instanceof',
]);

function skipBalanced(tokens, startIdx, openVal, closeVal) {
  let depth = 0;
  for (let i = startIdx; i < tokens.length; i++) {
    const t = tokens[i];
    if (t.type === 'punct') {
      if (t.value === openVal) depth++;
      else if (t.value === closeVal) {
        depth--;
        if (depth === 0) return i;
      }
    }
  }
  return tokens.length - 1;
}

function tokensToCompactText(tokens, startIdx, endIdx) {
  const parts = [];
  for (let i = startIdx; i <= endIdx && i < tokens.length; i++) {
    const t = tokens[i];
    if (t.type === 'string') parts.push(`'${t.value}'`);
    else if (t.type === 'template') parts.push(`\`${t.value}\``);
    else parts.push(t.value);
  }
  return parts
    .join(' ')
    .replace(/\s*([(\[.,:?])\s*/g, '$1')
    .replace(/\s*([)\]])/g, '$1')
    .replace(/([,:])\s*/g, '$1 ')
    .replace(/\s*=>\s*/g, '=>')
    .replace(/\s*<\s*/g, '<')
    .replace(/\s*>\s*/g, '>')
    .trim();
}

function skipDecorators(tokens, idx) {
  let i = idx;
  let decoStart = null;
  while (i < tokens.length && tokens[i].type === 'punct' && tokens[i].value === '@') {
    if (decoStart === null) decoStart = tokens[i].line;
    i++; // skip @
    while (i < tokens.length && tokens[i].type === 'ident') {
      i++;
      if (i < tokens.length && tokens[i].type === 'punct' && tokens[i].value === '.') {
        i++;
      } else {
        break;
      }
    }
    if (i < tokens.length && tokens[i].type === 'punct' && tokens[i].value === '<') {
      i = skipBalanced(tokens, i, '<', '>') + 1;
    }
    if (i < tokens.length && tokens[i].type === 'punct' && tokens[i].value === '(') {
      i = skipBalanced(tokens, i, '(', ')') + 1;
    }
  }
  return { nextIdx: i, decoStart };
}

/**
 * Find the end index (inclusive) of a statement or expression starting at `startIdx`,
 * respecting balanced `()`, `{}`, `[]`, and automatic semicolon insertion (ASI).
 */
function findStatementEnd(tokens, startIdx, stopLimit) {
  const limit = stopLimit !== undefined ? stopLimit : tokens.length;
  let pDepth = 0;
  let bDepth = 0;
  let sDepth = 0;
  let aDepth = 0;

  for (let i = startIdx; i < limit; i++) {
    const t = tokens[i];
    if (t.type === 'punct') {
      if (t.value === '(') pDepth++;
      else if (t.value === ')') pDepth = Math.max(0, pDepth - 1);
      else if (t.value === '{') bDepth++;
      else if (t.value === '}') {
        if (bDepth === 0 && pDepth === 0 && sDepth === 0) return Math.max(startIdx, i - 1);
        bDepth = Math.max(0, bDepth - 1);
      } else if (t.value === '[') sDepth++;
      else if (t.value === ']') sDepth = Math.max(0, sDepth - 1);
      else if (t.value === ';' && pDepth === 0 && bDepth === 0 && sDepth === 0) {
        return i;
      }
    }

    if (pDepth === 0 && bDepth === 0 && sDepth === 0 && aDepth === 0 && i + 1 < limit) {
      const next = tokens[i + 1];
      if (next.line > t.endLine) {
        const prevCont =
          (t.type === 'punct' && CONT_PREV_PUNCTS.has(t.value)) ||
          (t.type === 'ident' && CONT_PREV_KEYWORDS.has(t.value));
        const nextCont =
          (next.type === 'punct' && CONT_NEXT_PUNCTS.has(next.value)) ||
          (next.type === 'ident' && CONT_NEXT_KEYWORDS.has(next.value));
        if (!prevCont && !nextCont) {
          return i;
        }
      }
    }
  }
  return Math.max(startIdx, limit - 1);
}

/**
 * Extract called function/method identifiers from tokens in [startIdx, endIdx].
 */
function extractCallsFromTokens(tokens, startIdx, endIdx) {
  const found = [];
  const seen = new Set();

  function add(name) {
    if (!name || CALL_SKIP_KEYWORDS.has(name) || seen.has(name) || found.length >= MAX_CALLS_PER_SYM) return;
    seen.add(name);
    found.push(name);
  }

  for (let i = startIdx; i <= endIdx && i < tokens.length; i++) {
    const t = tokens[i];
    if (t.type !== 'ident') continue;
    if (CALL_SKIP_KEYWORDS.has(t.value)) continue;

    // Skip declaration names right after `function` or `class`
    const prev = i > startIdx ? tokens[i - 1] : null;
    if (prev && prev.type === 'ident' && (prev.value === 'function' || prev.value === 'class')) {
      continue;
    }

    let j = i + 1;
    // Handle optional chaining call: fn?.(
    if (j <= endIdx && tokens[j].type === 'punct' && tokens[j].value === '?.') {
      j++;
    }
    // Handle generic call: fn<Type>(
    if (j <= endIdx && tokens[j].type === 'punct' && tokens[j].value === '<') {
      const closeAngle = skipBalanced(tokens, j, '<', '>');
      if (closeAngle + 1 <= endIdx && tokens[closeAngle + 1].type === 'punct' && tokens[closeAngle + 1].value === '(') {
        j = closeAngle + 1;
      }
    }

    if (j <= endIdx && tokens[j].type === 'punct' && tokens[j].value === '(') {
      // Check if preceded by `.` or `?.` for `obj.method(`
      if (prev && prev.type === 'punct' && (prev.value === '.' || prev.value === '?.')) {
        const obj = i >= startIdx + 2 ? tokens[i - 2] : null;
        if (obj && obj.type === 'ident' && (obj.value === 'this' || !CALL_SKIP_KEYWORDS.has(obj.value))) {
          add(`${obj.value}.${t.value}`);
        } else {
          add(t.value);
        }
      } else {
        add(t.value);
      }
    }
  }

  return found;
}

/**
 * Scan optional return type after `)` up to `{`, `=>`, or `;`.
 */
function parseReturnType(tokens, idx, stopTokens) {
  let i = idx;
  if (i >= tokens.length || tokens[i].type !== 'punct' || tokens[i].value !== ':') {
    return { ret: '', nextIdx: i };
  }
  i++; // skip ':'
  const start = i;
  let p = 0;
  let b = 0;
  let s = 0;
  let a = 0;
  while (i < tokens.length) {
    const t = tokens[i];
    if (t.type === 'punct') {
      if (p === 0 && b === 0 && s === 0 && a === 0 && stopTokens.has(t.value)) {
        break;
      }
      if (t.value === '(') p++;
      else if (t.value === ')') p = Math.max(0, p - 1);
      else if (t.value === '{') b++;
      else if (t.value === '}') b = Math.max(0, b - 1);
      else if (t.value === '[') s++;
      else if (t.value === ']') s = Math.max(0, s - 1);
      else if (t.value === '<') a++;
      else if (t.value === '>') a = Math.max(0, a - 1);
    }
    i++;
  }
  const ret = i > start ? tokensToCompactText(tokens, start, i - 1) : '';
  return { ret, nextIdx: i };
}

/**
 * Try to parse an arrow function or function expression starting at `idx`.
 * Returns null if not a function initializer, or { isAsync, sig, bodyStart, bodyEnd, endIdx }.
 */
function tryParseFnInitializer(tokens, idx, limit) {
  let i = idx;
  const maxIdx = limit !== undefined ? limit : tokens.length;

  // Unwrap leading parentheses around arrow/function: `((a) => ...)`
  let unwrappedParenEnd = -1;
  if (i < maxIdx && tokens[i].type === 'punct' && tokens[i].value === '(') {
    const closeP = skipBalanced(tokens, i, '(', ')');
    // Only unwrap if NOT an arrow param list itself (i.e. next after closeP is not => or :)
    const afterClose = closeP + 1 < maxIdx ? tokens[closeP + 1] : null;
    const isArrowParams = afterClose && afterClose.type === 'punct' && (afterClose.value === '=>' || afterClose.value === ':');
    if (!isArrowParams && closeP > i + 1) {
      const inner = tryParseFnInitializer(tokens, i + 1, closeP);
      if (inner) {
        return { ...inner, endIdx: Math.max(inner.endIdx, closeP) };
      }
    }
    unwrappedParenEnd = closeP;
  }

  let isAsync = false;
  if (i < maxIdx && tokens[i].type === 'ident' && tokens[i].value === 'async') {
    isAsync = true;
    i++;
  }

  // Case 1: `function [*] [name] [<T>] (params) [: Ret] { body }`
  if (i < maxIdx && tokens[i].type === 'ident' && tokens[i].value === 'function') {
    i++;
    if (i < maxIdx && tokens[i].type === 'punct' && tokens[i].value === '*') i++;
    if (i < maxIdx && tokens[i].type === 'ident') i++;
    if (i < maxIdx && tokens[i].type === 'punct' && tokens[i].value === '<') {
      i = skipBalanced(tokens, i, '<', '>') + 1;
    }
    if (i < maxIdx && tokens[i].type === 'punct' && tokens[i].value === '(') {
      const closeP = skipBalanced(tokens, i, '(', ')');
      const rawArgs = tokensToCompactText(tokens, i, closeP);
      const { ret, nextIdx } = parseReturnType(tokens, closeP + 1, new Set(['{', ';']));
      if (nextIdx < maxIdx && tokens[nextIdx].type === 'punct' && tokens[nextIdx].value === '{') {
        const closeB = skipBalanced(tokens, nextIdx, '{', '}');
        return {
          isAsync,
          sig: formatSignature(rawArgs, ret),
          bodyStart: nextIdx,
          bodyEnd: closeB,
          endIdx: closeB,
        };
      }
    }
    return null;
  }

  // Case 2: Arrow function `[<T>] (params) [: Ret] => body` or `ident => body`
  if (i < maxIdx && tokens[i].type === 'punct' && tokens[i].value === '<') {
    i = skipBalanced(tokens, i, '<', '>') + 1;
  }

  if (i < maxIdx && tokens[i].type === 'punct' && tokens[i].value === '(') {
    const closeP = skipBalanced(tokens, i, '(', ')');
    const rawArgs = tokensToCompactText(tokens, i, closeP);
    const { ret, nextIdx } = parseReturnType(tokens, closeP + 1, new Set(['=>', ';', '{']));
    if (nextIdx < maxIdx && tokens[nextIdx].type === 'punct' && tokens[nextIdx].value === '=>') {
      const bodyStart = nextIdx + 1;
      let bodyEnd = bodyStart;
      if (bodyStart < maxIdx && tokens[bodyStart].type === 'punct' && tokens[bodyStart].value === '{') {
        bodyEnd = skipBalanced(tokens, bodyStart, '{', '}');
      } else {
        bodyEnd = findStatementEnd(tokens, bodyStart, maxIdx);
      }
      return {
        isAsync,
        sig: formatSignature(rawArgs, ret),
        bodyStart,
        bodyEnd,
        endIdx: bodyEnd,
      };
    }
    return null;
  }

  if (i + 1 < maxIdx && tokens[i].type === 'ident' && tokens[i + 1].type === 'punct' && tokens[i + 1].value === '=>') {
    const rawArgs = `(${tokens[i].value})`;
    const bodyStart = i + 2;
    let bodyEnd = bodyStart;
    if (bodyStart < maxIdx && tokens[bodyStart].type === 'punct' && tokens[bodyStart].value === '{') {
      bodyEnd = skipBalanced(tokens, bodyStart, '{', '}');
    } else {
      bodyEnd = findStatementEnd(tokens, bodyStart, maxIdx);
    }
    return {
      isAsync,
      sig: formatSignature(rawArgs, ''),
      bodyStart,
      bodyEnd,
      endIdx: bodyEnd,
    };
  }

  void unwrappedParenEnd;
  return null;
}

/**
 * Detect React HOC wrappers: `React.memo(...)`, `memo(...)`, `React.forwardRef(...)`,
 * `forwardRef(...)`, `React.lazy(...)`, `observer(...)`, `styled.div(...)`.
 */
function tryParseHocInitializer(tokens, idx, limit) {
  let i = idx;
  const maxIdx = limit !== undefined ? limit : tokens.length;
  if (i >= maxIdx || tokens[i].type !== 'ident') return null;

  let callee = tokens[i].value;
  let j = i + 1;
  if (j + 1 < maxIdx && tokens[j].type === 'punct' && tokens[j].value === '.' && tokens[j + 1].type === 'ident') {
    const prop = tokens[j + 1].value;
    if (callee === 'React' || callee === 'styled' || HOC_CALLEES.has(prop)) {
      callee = prop;
      j += 2;
    } else {
      return null;
    }
  } else if (!HOC_CALLEES.has(callee)) {
    return null;
  }

  // Optional generic args: React.forwardRef<HTMLDivElement, Props>(...)
  if (j < maxIdx && tokens[j].type === 'punct' && tokens[j].value === '<') {
    j = skipBalanced(tokens, j, '<', '>') + 1;
  }
  if (j >= maxIdx || tokens[j].type !== 'punct' || tokens[j].value !== '(') return null;

  const closeP = skipBalanced(tokens, j, '(', ')');
  // Look inside arguments for an inner arrow/function or nested HOC
  let inner = tryParseFnInitializer(tokens, j + 1, closeP);
  if (!inner) {
    inner = tryParseHocInitializer(tokens, j + 1, closeP);
  }
  return {
    isAsync: inner ? inner.isAsync : false,
    sig: inner ? inner.sig : '',
    bodyStart: inner ? inner.bodyStart : j,
    bodyEnd: inner ? inner.bodyEnd : closeP,
    endIdx: closeP,
  };
}

const CLASS_MODIFIERS = new Set([
  'public', 'private', 'protected', 'static', 'readonly', 'abstract',
  'override', 'async', 'declare', 'accessor',
]);

function parseClassMembers(tokens, startIdx, endIdx, className, calls) {
  const methods = [];
  let i = startIdx;

  while (i < endIdx) {
    if (tokens[i].type === 'punct' && tokens[i].value === ';') {
      i++;
      continue;
    }

    const { nextIdx, decoStart } = skipDecorators(tokens, i);
    i = nextIdx;
    if (i >= endIdx) break;

    const memberStartLine = decoStart !== null ? decoStart : tokens[i].line;
    let isPrivate = false;
    let isAccessor = false;

    while (i < endIdx && tokens[i].type === 'ident' && CLASS_MODIFIERS.has(tokens[i].value)) {
      if (tokens[i].value === 'private') isPrivate = true;
      i++;
    }

    // `static { ... }` initialization block
    if (i < endIdx && tokens[i].type === 'punct' && tokens[i].value === '{') {
      i = skipBalanced(tokens, i, '{', '}') + 1;
      continue;
    }

    // `get prop()` / `set prop(v)` — only when followed by another member name
    if (
      i + 1 < endIdx &&
      tokens[i].type === 'ident' &&
      (tokens[i].value === 'get' || tokens[i].value === 'set') &&
      (tokens[i + 1].type === 'ident' || tokens[i + 1].type === 'string' || tokens[i + 1].value === '[')
    ) {
      isAccessor = true;
      i++;
    }

    // Generator method `*gen()`
    if (i < endIdx && tokens[i].type === 'punct' && tokens[i].value === '*') {
      i++;
    }

    if (i >= endIdx) break;

    let mname = '';
    if (tokens[i].type === 'ident' || tokens[i].type === 'string') {
      mname = tokens[i].value;
      i++;
    } else if (tokens[i].type === 'punct' && tokens[i].value === '[') {
      // Computed property name `[Symbol.iterator]` or index signature `[key: string]: any`
      const closeS = skipBalanced(tokens, i, '[', ']');
      mname = tokensToCompactText(tokens, i, closeS);
      i = closeS + 1;
    } else {
      i++;
      continue;
    }

    // Optional `?` or definite `!`
    if (i < endIdx && tokens[i].type === 'punct' && (tokens[i].value === '?' || tokens[i].value === '!')) {
      i++;
    }

    // Method generic `<T>`
    if (i < endIdx && tokens[i].type === 'punct' && tokens[i].value === '<') {
      i = skipBalanced(tokens, i, '<', '>') + 1;
    }

    // Case 1: Method / Constructor / Getter / Setter: `name(params) [: Ret] { ... }`
    if (i < endIdx && tokens[i].type === 'punct' && tokens[i].value === '(') {
      const closeP = skipBalanced(tokens, i, '(', ')');
      const rawArgs = tokensToCompactText(tokens, i, closeP);
      const { ret, nextIdx: afterRet } = parseReturnType(tokens, closeP + 1, new Set(['{', ';']));
      if (afterRet < endIdx && tokens[afterRet].type === 'punct' && tokens[afterRet].value === '{') {
        const closeB = skipBalanced(tokens, afterRet, '{', '}');
        methods.push({
          kind: 'method',
          name: mname,
          start: memberStartLine,
          end: tokens[closeB].endLine,
          sig: formatSignature(rawArgs, ret),
          exported: !isPrivate && !mname.startsWith('_') && !mname.startsWith('#'),
        });
        const c = extractCallsFromTokens(tokens, afterRet + 1, closeB - 1);
        if (c.length) calls[`${className}.${mname}`] = c;
        i = closeB + 1;
        continue;
      }
      // Abstract or overload signature ending in `;` or newline
      const stmtEnd = findStatementEnd(tokens, afterRet, endIdx);
      methods.push({
        kind: 'method',
        name: mname,
        start: memberStartLine,
        end: tokens[stmtEnd].endLine,
        sig: formatSignature(rawArgs, ret),
        exported: !isPrivate && !mname.startsWith('_') && !mname.startsWith('#'),
      });
      i = stmtEnd + 1;
      continue;
    }

    // Case 2: Property with optional type annotation and `= arrow/function`
    if (!isAccessor) {
      let k = i;
      if (k < endIdx && tokens[k].type === 'punct' && tokens[k].value === ':') {
        const parsed = parseReturnType(tokens, k, new Set(['=', ';']));
        k = parsed.nextIdx;
      }
      if (k < endIdx && tokens[k].type === 'punct' && tokens[k].value === '=') {
        const fnInit = tryParseFnInitializer(tokens, k + 1, endIdx);
        if (fnInit) {
          methods.push({
            kind: 'method',
            name: mname,
            start: memberStartLine,
            end: tokens[fnInit.endIdx].endLine,
            sig: fnInit.sig,
            exported: !isPrivate && !mname.startsWith('_') && !mname.startsWith('#'),
          });
          const c = extractCallsFromTokens(tokens, fnInit.bodyStart, fnInit.bodyEnd);
          if (c.length) calls[`${className}.${mname}`] = c;
          i = fnInit.endIdx + 1;
          if (i < endIdx && tokens[i].type === 'punct' && tokens[i].value === ';') i++;
          continue;
        }
      }
    }

    // Regular field property — skip cleanly to end of statement
    const fieldEnd = findStatementEnd(tokens, Math.max(startIdx, i - 1), endIdx);
    i = fieldEnd + 1;
  }

  return methods;
}

function parseWithNodeLexer(filePath, source) {
  const jsx = isJsxFile(filePath);
  const tokens = tokenize(source, jsx);
  const n = tokens.length;

  const symbols = [];
  const imports = [];
  const seenImports = new Set();
  const calls = {};
  const deferredExports = new Set();

  function addImport(spec) {
    if (spec && !seenImports.has(spec)) {
      seenImports.add(spec);
      imports.push(spec);
    }
  }

  // Pass 1: Extract static imports, re-exports, dynamic `import(...)`, and `require(...)`
  let depth = 0;
  for (let i = 0; i < n; i++) {
    const t = tokens[i];
    if (t.type === 'punct') {
      if (t.value === '{') depth++;
      else if (t.value === '}') depth = Math.max(0, depth - 1);
    }

    // Dynamic `import('...')` or `require('...')` at any depth
    if (t.type === 'ident' && (t.value === 'import' || t.value === 'require')) {
      if (
        i + 3 < n &&
        tokens[i + 1].type === 'punct' && tokens[i + 1].value === '(' &&
        (tokens[i + 2].type === 'string' || tokens[i + 2].type === 'template') &&
        tokens[i + 3].type === 'punct' && tokens[i + 3].value === ')'
      ) {
        addImport(tokens[i + 2].value);
        continue;
      }
    }

    // Top-level static `import` and `export ... from '...'`
    if (depth === 0 && t.type === 'ident' && t.value === 'import') {
      // Side-effect import: `import 'pkg'`
      if (i + 1 < n && tokens[i + 1].type === 'string') {
        addImport(tokens[i + 1].value);
        continue;
      }
      // `import ... from 'pkg'`
      let j = i + 1;
      let brace = 0;
      while (j < n) {
        if (tokens[j].type === 'punct') {
          if (tokens[j].value === '{') brace++;
          else if (tokens[j].value === '}') brace = Math.max(0, brace - 1);
          else if (tokens[j].value === ';' && brace === 0) break;
        }
        if (brace === 0 && tokens[j].type === 'ident' && tokens[j].value === 'from' && j + 1 < n && tokens[j + 1].type === 'string') {
          addImport(tokens[j + 1].value);
          break;
        }
        if (brace === 0 && j > i + 1 && tokens[j].line > tokens[j - 1].endLine && tokens[j].type === 'ident' &&
            (tokens[j].value === 'export' || tokens[j].value === 'import' || tokens[j].value === 'const' || tokens[j].value === 'function' || tokens[j].value === 'class')) {
          break;
        }
        j++;
      }
      continue;
    }

    if (depth === 0 && t.type === 'ident' && t.value === 'export') {
      let j = i + 1;
      if (j < n && tokens[j].type === 'ident' && tokens[j].value === 'type') j++;
      if (j < n && ((tokens[j].type === 'punct' && tokens[j].value === '*') || (tokens[j].type === 'punct' && tokens[j].value === '{'))) {
        if (tokens[j].value === '{') {
          const closeB = skipBalanced(tokens, j, '{', '}');
          const after = closeB + 1;
          if (after + 1 < n && tokens[after].type === 'ident' && tokens[after].value === 'from' && tokens[after + 1].type === 'string') {
            addImport(tokens[after + 1].value);
          } else {
            // Local named export: `export { foo, bar as baz }`
            for (let k = j + 1; k < closeB; k++) {
              if (tokens[k].type === 'ident') {
                const prev = tokens[k - 1];
                if (!prev || prev.value !== 'as') {
                  if (tokens[k].value !== 'type' && tokens[k].value !== 'as') {
                    deferredExports.add(tokens[k].value);
                  }
                }
              }
            }
          }
        } else {
          // `export * [as ns] from 'spec'`
          let k = j + 1;
          while (k < n && k < j + 6) {
            if (tokens[k].type === 'ident' && tokens[k].value === 'from' && k + 1 < n && tokens[k + 1].type === 'string') {
              addImport(tokens[k + 1].value);
              break;
            }
            k++;
          }
        }
      }
    }
  }

  // Pass 2: Top-level declarations
  let i = 0;
  let nonExportConsts = 0;

  while (i < n) {
    if (tokens[i].type === 'punct' && tokens[i].value === ';') {
      i++;
      continue;
    }

    const { nextIdx: afterDeco, decoStart } = skipDecorators(tokens, i);
    i = afterDeco;
    if (i >= n) break;

    const stmtStartIdx = i;
    const stmtStartLine = decoStart !== null ? decoStart : tokens[i].line;

    // Skip static import statements
    if (tokens[i].type === 'ident' && tokens[i].value === 'import') {
      const nextTok = i + 1 < n ? tokens[i + 1] : null;
      if (nextTok && nextTok.value !== '(' && nextTok.value !== '.') {
        i = findStatementEnd(tokens, i) + 1;
        continue;
      }
    }

    let exported = false;
    let isDefault = false;
    let isAsync = false;

    while (i < n && tokens[i].type === 'ident') {
      const w = tokens[i].value;
      if (w === 'export') {
        exported = true;
        i++;
      } else if (w === 'default' && exported) {
        isDefault = true;
        i++;
      } else if (w === 'declare' || w === 'abstract') {
        i++;
      } else if (w === 'async') {
        isAsync = true;
        i++;
      } else {
        break;
      }
    }

    if (i >= n) break;

    // `export { ... } [from '...']` or `export * from '...'`
    if (exported && !isDefault && tokens[i].type === 'punct' && (tokens[i].value === '{' || tokens[i].value === '*')) {
      i = findStatementEnd(tokens, stmtStartIdx) + 1;
      continue;
    }
    if (exported && !isDefault && tokens[i].type === 'ident' && tokens[i].value === 'type' &&
        i + 1 < n && tokens[i + 1].type === 'punct' && (tokens[i + 1].value === '{' || tokens[i + 1].value === '*')) {
      i = findStatementEnd(tokens, stmtStartIdx) + 1;
      continue;
    }

    // 1. Function Declaration
    if (tokens[i].type === 'ident' && tokens[i].value === 'function') {
      i++;
      if (i < n && tokens[i].type === 'punct' && tokens[i].value === '*') i++;
      let name = isDefault ? 'default' : '';
      if (i < n && tokens[i].type === 'ident') {
        name = tokens[i].value;
        i++;
      }
      if (i < n && tokens[i].type === 'punct' && tokens[i].value === '<') {
        i = skipBalanced(tokens, i, '<', '>') + 1;
      }
      let rawArgs = '()';
      let ret = '';
      if (i < n && tokens[i].type === 'punct' && tokens[i].value === '(') {
        const closeP = skipBalanced(tokens, i, '(', ')');
        rawArgs = tokensToCompactText(tokens, i, closeP);
        const parsedRet = parseReturnType(tokens, closeP + 1, new Set(['{', ';']));
        ret = parsedRet.ret;
        i = parsedRet.nextIdx;
      }
      let endIdx = i;
      if (i < n && tokens[i].type === 'punct' && tokens[i].value === '{') {
        const closeB = skipBalanced(tokens, i, '{', '}');
        endIdx = closeB;
        if (name) {
          const kind = jsx && isUpperStart(name) ? 'component' : (isAsync ? 'async fn' : 'fn');
          symbols.push({
            kind,
            name,
            start: stmtStartLine,
            end: tokens[closeB].endLine,
            sig: formatSignature(rawArgs, ret),
            exported,
          });
          const c = extractCallsFromTokens(tokens, i + 1, closeB - 1);
          if (c.length) calls[name] = c;
        }
        i = closeB + 1;
        continue;
      }
      // Ambient / overload declaration ending in `;`
      endIdx = findStatementEnd(tokens, Math.max(stmtStartIdx, i));
      if (name) {
        const kind = jsx && isUpperStart(name) ? 'component' : (isAsync ? 'async fn' : 'fn');
        symbols.push({
          kind,
          name,
          start: stmtStartLine,
          end: tokens[endIdx].endLine,
          sig: formatSignature(rawArgs, ret),
          exported,
        });
      }
      i = endIdx + 1;
      continue;
    }

    // 2. Class Declaration
    if (tokens[i].type === 'ident' && tokens[i].value === 'class') {
      i++;
      let name = isDefault ? 'default' : '';
      if (i < n && tokens[i].type === 'ident' && tokens[i].value !== 'extends' && tokens[i].value !== 'implements') {
        name = tokens[i].value;
        i++;
      }
      if (i < n && tokens[i].type === 'punct' && tokens[i].value === '<') {
        i = skipBalanced(tokens, i, '<', '>') + 1;
      }

      // Parse extends / implements heritage up to `{`
      const heritageParts = [];
      let curClause = '';
      let clauseStart = -1;
      while (i < n && !(tokens[i].type === 'punct' && tokens[i].value === '{')) {
        if (tokens[i].type === 'ident' && (tokens[i].value === 'extends' || tokens[i].value === 'implements')) {
          if (curClause && clauseStart >= 0 && i > clauseStart) {
            const text = tokensToCompactText(tokens, clauseStart, i - 1);
            heritageParts.push(curClause === 'extends' ? text : `implements ${text}`);
          }
          curClause = tokens[i].value;
          clauseStart = i + 1;
        }
        i++;
      }
      if (curClause && clauseStart >= 0 && i > clauseStart) {
        const text = tokensToCompactText(tokens, clauseStart, i - 1);
        heritageParts.push(curClause === 'extends' ? text : `implements ${text}`);
      }
      const heritage = heritageParts.length ? `(${truncate(heritageParts.join(' '), MAX_HERITAGE)})` : '';

      if (i < n && tokens[i].type === 'punct' && tokens[i].value === '{') {
        const closeB = skipBalanced(tokens, i, '{', '}');
        const methods = parseClassMembers(tokens, i + 1, closeB, name || 'default', calls);
        symbols.push({
          kind: 'class',
          name: name || 'default',
          start: stmtStartLine,
          end: tokens[closeB].endLine,
          sig: heritage,
          exported,
          methods,
        });
        i = closeB + 1;
        continue;
      }
      i = findStatementEnd(tokens, stmtStartIdx) + 1;
      continue;
    }

    // 3. Interface Declaration
    if (tokens[i].type === 'ident' && tokens[i].value === 'interface' && i + 1 < n && tokens[i + 1].type === 'ident') {
      const name = tokens[i + 1].value;
      i += 2;
      if (i < n && tokens[i].type === 'punct' && tokens[i].value === '<') {
        i = skipBalanced(tokens, i, '<', '>') + 1;
      }
      let sig = '';
      if (i < n && tokens[i].type === 'ident' && tokens[i].value === 'extends') {
        const extStart = i + 1;
        while (i < n && !(tokens[i].type === 'punct' && tokens[i].value === '{')) i++;
        if (i > extStart) {
          sig = `(${truncate(tokensToCompactText(tokens, extStart, i - 1), MAX_HERITAGE)})`;
        }
      }
      while (i < n && !(tokens[i].type === 'punct' && tokens[i].value === '{')) i++;
      if (i < n && tokens[i].type === 'punct' && tokens[i].value === '{') {
        const closeB = skipBalanced(tokens, i, '{', '}');
        symbols.push({
          kind: 'interface',
          name,
          start: stmtStartLine,
          end: tokens[closeB].endLine,
          sig,
          exported,
        });
        i = closeB + 1;
        continue;
      }
      i = findStatementEnd(tokens, stmtStartIdx) + 1;
      continue;
    }

    // 4. Type Alias Declaration
    if (tokens[i].type === 'ident' && tokens[i].value === 'type' && i + 1 < n && tokens[i + 1].type === 'ident') {
      const name = tokens[i + 1].value;
      let j = i + 2;
      if (j < n && tokens[j].type === 'punct' && tokens[j].value === '<') {
        j = skipBalanced(tokens, j, '<', '>') + 1;
      }
      if (j < n && tokens[j].type === 'punct' && tokens[j].value === '=') {
        const endIdx = findStatementEnd(tokens, j + 1);
        symbols.push({
          kind: 'type',
          name,
          start: stmtStartLine,
          end: tokens[endIdx].endLine,
          sig: '',
          exported,
        });
        i = endIdx + 1;
        continue;
      }
    }

    // 5. Enum Declaration (`enum` or `const enum`)
    if (
      tokens[i].type === 'ident' &&
      ((tokens[i].value === 'enum' && i + 1 < n && tokens[i + 1].type === 'ident') ||
        (tokens[i].value === 'const' && i + 2 < n && tokens[i + 1].type === 'ident' && tokens[i + 1].value === 'enum' && tokens[i + 2].type === 'ident'))
    ) {
      if (tokens[i].value === 'const') i++;
      const name = tokens[i + 1].value;
      i += 2;
      while (i < n && !(tokens[i].type === 'punct' && tokens[i].value === '{')) i++;
      if (i < n && tokens[i].type === 'punct' && tokens[i].value === '{') {
        const closeB = skipBalanced(tokens, i, '{', '}');
        symbols.push({
          kind: 'enum',
          name,
          start: stmtStartLine,
          end: tokens[closeB].endLine,
          sig: '',
          exported,
        });
        i = closeB + 1;
        continue;
      }
    }

    // 6. Variable Statement (`const` / `let` / `var` — arrow fns, React components, HOCs, consts)
    if (tokens[i].type === 'ident' && (tokens[i].value === 'const' || tokens[i].value === 'let' || tokens[i].value === 'var')) {
      const declKind = tokens[i].value;
      i++;
      if (i < n && tokens[i].type === 'ident') {
        const name = tokens[i].value;
        i++;
        let typeAnn = '';
        if (i < n && tokens[i].type === 'punct' && tokens[i].value === ':') {
          const parsed = parseReturnType(tokens, i, new Set(['=', ';']));
          typeAnn = parsed.ret;
          i = parsed.nextIdx;
        }
        if (i < n && tokens[i].type === 'punct' && tokens[i].value === '=') {
          const initIdx = i + 1;
          const fnInit = tryParseFnInitializer(tokens, initIdx);
          if (fnInit) {
            const isComp = (jsx && isUpperStart(name)) || REACT_FC_RE.test(typeAnn);
            const kind = isComp ? 'component' : (fnInit.isAsync ? 'async fn' : 'fn');
            symbols.push({
              kind,
              name,
              start: stmtStartLine,
              end: tokens[fnInit.endIdx].endLine,
              sig: fnInit.sig,
              exported,
            });
            const c = extractCallsFromTokens(tokens, fnInit.bodyStart, fnInit.bodyEnd);
            if (c.length) calls[name] = c;
            i = fnInit.endIdx + 1;
            if (i < n && tokens[i].type === 'punct' && tokens[i].value === ';') i++;
            continue;
          }

          const hocInit = tryParseHocInitializer(tokens, initIdx);
          if (hocInit) {
            const isComp = isUpperStart(name) || REACT_FC_RE.test(typeAnn) || jsx;
            symbols.push({
              kind: isComp ? 'component' : 'fn',
              name,
              start: stmtStartLine,
              end: tokens[hocInit.endIdx].endLine,
              sig: hocInit.sig,
              exported,
            });
            const c = extractCallsFromTokens(tokens, hocInit.bodyStart, hocInit.bodyEnd);
            if (c.length) calls[name] = c;
            i = hocInit.endIdx + 1;
            if (i < n && tokens[i].type === 'punct' && tokens[i].value === ';') i++;
            continue;
          }

          const endIdx = findStatementEnd(tokens, initIdx);
          if (declKind === 'const' && (exported || nonExportConsts < MAX_NON_EXPORT_CONSTS)) {
            if (!exported) nonExportConsts += 1;
            symbols.push({
              kind: 'const',
              name,
              start: stmtStartLine,
              end: tokens[endIdx].endLine,
              sig: '',
              exported,
            });
          }
          i = endIdx + 1;
          continue;
        }
      }
      i = findStatementEnd(tokens, stmtStartIdx) + 1;
      continue;
    }

    // 7. `export default <expr>` (identifier, arrow function, or HOC)
    if (exported && isDefault) {
      const fnInit = tryParseFnInitializer(tokens, i);
      if (fnInit) {
        symbols.push({
          kind: fnInit.isAsync ? 'async fn' : 'fn',
          name: 'default',
          start: stmtStartLine,
          end: tokens[fnInit.endIdx].endLine,
          sig: fnInit.sig,
          exported: true,
        });
        const c = extractCallsFromTokens(tokens, fnInit.bodyStart, fnInit.bodyEnd);
        if (c.length) calls.default = c;
        i = fnInit.endIdx + 1;
        continue;
      }
      const hocInit = tryParseHocInitializer(tokens, i);
      if (hocInit) {
        symbols.push({
          kind: 'component',
          name: 'default',
          start: stmtStartLine,
          end: tokens[hocInit.endIdx].endLine,
          sig: hocInit.sig,
          exported: true,
        });
        const c = extractCallsFromTokens(tokens, hocInit.bodyStart, hocInit.bodyEnd);
        if (c.length) calls.default = c;
        i = hocInit.endIdx + 1;
        continue;
      }
      if (tokens[i].type === 'ident') {
        const nextTok = i + 1 < n ? tokens[i + 1] : null;
        if (!nextTok || nextTok.value === ';' || nextTok.line > tokens[i].endLine) {
          deferredExports.add(tokens[i].value);
        }
      }
      i = findStatementEnd(tokens, stmtStartIdx) + 1;
      continue;
    }

    // Skip any other top-level statement cleanly (avoiding descending into nested blocks)
    if (tokens[i].type === 'punct' && tokens[i].value === '{') {
      i = skipBalanced(tokens, i, '{', '}') + 1;
    } else {
      const endIdx = findStatementEnd(tokens, stmtStartIdx);
      i = Math.max(stmtStartIdx + 1, endIdx + 1);
    }
  }

  if (deferredExports.size > 0) {
    for (const sym of symbols) {
      if (deferredExports.has(sym.name)) {
        sym.exported = true;
      }
    }
  }

  return { symbols, imports, calls };
}

// ---------------------------------------------------------------------------
// File Batch Runner & CLI Entry Point
// ---------------------------------------------------------------------------

const MAX_FILE_BYTES = 2 * 1024 * 1024;

function parseFiles(rootDir, filePaths, forceLexer, inlineSources) {
  const ts = resolveTypeScript(rootDir, forceLexer);
  const parserName = ts ? 'typescript' : 'node-lexer';
  const results = {};

  for (const rawPath of filePaths) {
    try {
      let source;
      if (inlineSources && Object.prototype.hasOwnProperty.call(inlineSources, rawPath)) {
        source = String(inlineSources[rawPath]);
      } else {
        const st = fs.statSync(rawPath);
        if (st.size > MAX_FILE_BYTES) {
          results[rawPath] = {
            symbols: [],
            imports: [],
            calls: {},
            skipped: `file exceeds ${MAX_FILE_BYTES} bytes`,
          };
          continue;
        }
        source = fs.readFileSync(rawPath, 'utf8');
      }
      results[rawPath] = ts
        ? parseWithTypeScript(ts, rawPath, source)
        : parseWithNodeLexer(rawPath, source);
    } catch (err) {
      results[rawPath] = {
        symbols: [],
        imports: [],
        calls: {},
        error: err && err.message ? err.message : String(err),
      };
    }
  }

  return { parser: parserName, files: results };
}

function readStdinUtf8() {
  return new Promise((resolve, reject) => {
    const chunks = [];
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', (chunk) => chunks.push(chunk));
    process.stdin.on('end', () => resolve(chunks.join('')));
    process.stdin.on('error', reject);
  });
}

function printHelp() {
  process.stdout.write(
    [
      'Usage:',
      '  node vibe_ts_ast.mjs --batch [--lexer]',
      '    Reads JSON {"root": "...", "files": ["..."]} from stdin.',
      '  node vibe_ts_ast.mjs [--root DIR] [--lexer] [--pretty] <file1> [file2 ...]',
      '    Parses specified TS/JS/JSX/TSX files and prints JSON.',
      '',
      'Options:',
      '  --batch       Read batch job JSON from stdin',
      '  --root DIR    Repository root used to resolve local typescript package',
      '  --lexer       Force built-in zero-dependency lexer/parser',
      '  --pretty      Pretty-print JSON output',
      '  -h, --help    Show this help message',
    ].join('\n') + '\n'
  );
}

async function main() {
  const args = process.argv.slice(2);
  let batchMode = false;
  let forceLexer = false;
  let pretty = false;
  let rootDir = '';
  const files = [];

  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (a === '-h' || a === '--help') {
      printHelp();
      return 0;
    } else if (a === '--batch') {
      batchMode = true;
    } else if (a === '--lexer') {
      forceLexer = true;
    } else if (a === '--pretty') {
      pretty = true;
    } else if (a === '--root' && i + 1 < args.length) {
      rootDir = args[++i];
    } else if (a.startsWith('-')) {
      process.stderr.write(`Error: unknown option: ${a}\n`);
      return 2;
    } else {
      files.push(a);
    }
  }

  if (batchMode) {
    let payload;
    try {
      const raw = await readStdinUtf8();
      payload = JSON.parse(raw || '{}');
    } catch (err) {
      process.stderr.write(`Error: invalid batch JSON on stdin: ${err.message}\n`);
      return 2;
    }
    const batchRoot = typeof payload.root === 'string' ? payload.root : rootDir;
    const batchFiles = Array.isArray(payload.files) ? payload.files : [];
    const inlineSources =
      payload.sources && typeof payload.sources === 'object' ? payload.sources : null;
    const output = parseFiles(batchRoot, batchFiles, forceLexer, inlineSources);
    process.stdout.write(JSON.stringify(output, null, pretty ? 2 : undefined) + '\n');
    return 0;
  }

  if (files.length === 0) {
    printHelp();
    return 2;
  }

  const effectiveRoot = rootDir || path.dirname(path.resolve(files[0]));
  const output = parseFiles(effectiveRoot, files, forceLexer);
  process.stdout.write(JSON.stringify(output, null, pretty ? 2 : undefined) + '\n');
  return 0;
}

main().then(
  (code) => {
    if (code) process.exitCode = code;
  },
  (err) => {
    process.stderr.write(`Fatal: ${err && err.message ? err.message : String(err)}\n`);
    process.exitCode = 1;
  }
);
