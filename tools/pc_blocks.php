<?php
/**
 * Exact blocks of PHP files from the PHP tokenizer (strings, heredoc, comments, {$var} handled) for where.py --show.
 *   php .claude/promptclever/tools/pc_blocks.php <file> [file …]
 * Output JSON {file: [{name, class, kind, start, end}]} — start = first line of the docblock / attributes / modifiers,
 * end = line of the closing brace (or `;` of an abstract / interface method). Unparsable file → {file: null}.
 */
$out = [];
foreach (array_slice($argv, 1) as $file) {
	$code = @file_get_contents($file);
	if ($code === false) {
		$out[$file] = null;
		continue;
	}
	try {
		$tokens = token_get_all($code, TOKEN_PARSE);
	} catch (Throwable $e) {
		$out[$file] = null;
		continue;
	}
	// normalise: [id, text, line]
	$t = [];
	$line = 1;
	foreach ($tokens as $tok) {
		if (is_array($tok)) {
			$line = $tok[2];
			$t[] = $tok;
		} else {
			$t[] = [0, $tok, $line];
		}
		$line += substr_count(is_array($tok) ? $tok[1] : $tok, "\n");
	}
	$n = count($t);
	$skip = [T_WHITESPACE, T_COMMENT];
	$lead = [T_PUBLIC, T_PROTECTED, T_PRIVATE, T_STATIC, T_ABSTRACT, T_FINAL, T_DOC_COMMENT, T_ATTRIBUTE, T_WHITESPACE, T_COMMENT];
	if (defined('T_READONLY')) {
		$lead[] = T_READONLY;
	}
	$blocks = [];
	$depth = 0;
	$classStack = []; // [name, depth at which its body opened]
	$pending = [];    // blocks waiting for their opening brace: [index into $blocks, kind]
	for ($i = 0; $i < $n; $i++) {
		[$id, $text, $ln] = $t[$i];
		$isClass = in_array($id, [T_CLASS, T_INTERFACE, T_TRAIT], true) || (defined('T_ENUM') && $id === T_ENUM);
		if ($isClass || $id === T_FUNCTION) {
			// previous meaningful token: `::class`, `new class` → not a declaration
			$p = $i - 1;
			while ($p >= 0 && in_array($t[$p][0], $skip, true)) {
				$p--;
			}
			if ($isClass && $p >= 0 && in_array($t[$p][0], [T_DOUBLE_COLON, T_NEW], true)) {
				continue;
			}
			$k = $i + 1;
			while ($k < $n && (in_array($t[$k][0], $skip, true) || $t[$k][1] === '&')) {
				$k++;
			}
			if ($k >= $n || $t[$k][0] !== T_STRING) {
				continue; // closure / anonymous class
			}
			// start: walk back over modifiers, attributes, docblock
			$s = $i;
			$q = $i - 1;
			// a blank line ends the walk: a comment separated from the declaration is not its doc
			while ($q >= 0 && (in_array($t[$q][0], $lead, true) || $t[$q][1] === ']' || $t[$q][1] === '#[')
				&& !($t[$q][0] === T_WHITESPACE && substr_count($t[$q][1], "\n") >= 2)) {
				if ($t[$q][0] !== T_WHITESPACE) {
					$s = $q;
				}
				$q--;
			}
			$start = $t[$s][2];
			if ($t[$s][0] === T_WHITESPACE) {
				$start++;
			}
			$blocks[] = ['name' => $t[$k][1], 'class' => $isClass ? null : ($classStack ? end($classStack)[0] : null),
			             'kind' => $isClass ? strtolower($text) : ($classStack ? 'method' : 'function'), 'start' => $start, 'end' => null];
			$pending[] = [count($blocks) - 1, $isClass, $depth];
			$i = $k;
			continue;
		}
		if ($text === '{' || $id === T_CURLY_OPEN || $id === T_DOLLAR_OPEN_CURLY_BRACES) {
			if ($pending && end($pending)[2] === $depth) {
				[$b, $isCls] = array_pop($pending);
				$blocks[$b]['_depth'] = $depth;
				if ($isCls) {
					$classStack[] = [$blocks[$b]['name'], $depth];
				}
			}
			$depth++;
			continue;
		}
		if ($text === ';' && $pending && end($pending)[2] === $depth) {
			// abstract / interface method: no body (parens of the signature do not change $depth)
			[$b] = array_pop($pending);
			$blocks[$b]['end'] = $ln;
			continue;
		}
		if ($text === '}') {
			$depth--;
			for ($b = count($blocks) - 1; $b >= 0; $b--) {
				if ($blocks[$b]['end'] === null && isset($blocks[$b]['_depth']) && $blocks[$b]['_depth'] === $depth) {
					$blocks[$b]['end'] = $ln;
					break;
				}
			}
			if ($classStack && end($classStack)[1] === $depth) {
				array_pop($classStack);
			}
		}
	}
	foreach ($blocks as &$b) {
		unset($b['_depth']);
	}
	unset($b);
	$out[$file] = array_values(array_filter($blocks, fn($b) => $b['end'] !== null));
}
echo json_encode($out, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
