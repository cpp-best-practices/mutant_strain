import unittest

from mutant_strain import lexer_engine
from mutant_strain.declarations import BlockKind, read_layout
from mutant_strain.lexer import branch_points, compiled, tokenize


def operators(source: str) -> list[str]:
    """The operators the lexer engine would mutate in `source`, in their order."""
    return [site.text for site in lexer_engine.operator_sites(source)]


def block_kinds(source: str) -> list[BlockKind]:
    """What the braces of `source` that hold statements are, in their order."""
    tokens = tokenize(source)
    code = compiled(tokens)
    layout = read_layout(code, frozenset(lexer_engine.template_bracket_indices(code)), branch_points(tokens))
    return [block.kind for _, block in sorted(layout.blocks.items())]


class ParameterTest(unittest.TestCase):
    def test_a_pointer_or_reference_parameter_of_a_named_type_is_no_operator(self) -> None:
        self.assertEqual(operators("void swap(Node* other); void take(Node&& node); void both(Node* a, Node&& b);"), [])

    def test_a_default_argument_is_an_expression(self) -> None:
        self.assertEqual(operators("void f(int n = a * b, Node* next = c && d, Node* last);"), ["*", "&&"])

    def test_the_parameters_of_a_member_function_and_of_a_constructor_declare(self) -> None:
        self.assertEqual(operators("struct S { void f(Node* a); S(Node&& b); };"), [])

    def test_the_parameters_of_a_function_passed_as_a_parameter_declare(self) -> None:
        self.assertEqual(operators("void each(void (*visit)(Node* node, Node&& last), Node* first);"), [])

    def test_the_arguments_of_a_call_in_a_function_body_are_expressions(self) -> None:
        self.assertEqual(operators("void f() { g(a * b, c && d); }"), ["*", "&&"])

    def test_the_parentheses_of_decltype_alignas_and_noexcept_hold_an_expression(self) -> None:
        self.assertEqual(
            operators("decltype(a * b) f() noexcept(c && d); alignas(e * f) char buffer;"), ["*", "&&", "*"]
        )

    def test_a_declaration_goes_on_after_the_parentheses_of_decltype(self) -> None:
        self.assertEqual(operators("decltype(auto) get(F&& f, Node* n);"), [])

    def test_what_a_static_assert_checks_is_an_expression(self) -> None:
        self.assertEqual(operators("static_assert(a * b == 6); _Static_assert(c && d);"), ["*", "==", "&&"])

    def test_a_literal_among_what_reads_as_parameters_makes_them_an_expression(self) -> None:
        self.assertEqual(operators('CHECK(2 * n); CHECK("text" && flag);'), ["*", "&&"])

    def test_what_a_requires_clause_demands_is_an_expression(self) -> None:
        self.assertEqual(operators("template <typename T> requires C<T> && D<T> void f();"), ["&&"])


class QualifiedTypeTest(unittest.TestCase):
    def test_a_type_that_a_qualifier_starts_declares_wherever_it_stands(self) -> None:
        for source in (
            "std::function<void(const Name &name, const char *text)> callback;",
            "std::function<void(volatile Value* value, Value const& other)> callback;",
            "void f() { each(values, [](auto it, const Value& value) { use(it, value); }); }",
        ):
            with self.subTest(source=source):
                self.assertEqual(operators(source), [])

    def test_a_value_after_a_type_that_a_qualifier_starts_is_an_expression(self) -> None:
        self.assertEqual(operators("void f() { g(sizeof(const Value&), a * b, c & d); }"), ["*", "&"])

    def test_a_qualifier_after_a_value_starts_a_type_again(self) -> None:
        self.assertEqual(operators("void f() { g(a * b, static_cast<const Value*>(c), const Value& d); }"), ["*"])


class LambdaAndCatchTest(unittest.TestCase):
    def test_the_parameters_of_a_lambda_declare(self) -> None:
        source = "void f() { each([&](Node* node, Value& value, Other&& other) { use(node); }); }"
        self.assertEqual(operators(source), [])

    def test_the_arguments_of_a_call_of_what_a_subscript_gives_are_expressions(self) -> None:
        self.assertEqual(operators("void f() { handlers[i](a * b, c & d); (*table)[j](e && g); }"), ["*", "&", "&&"])

    def test_a_lambda_that_captures_a_name_declares_its_parameters(self) -> None:
        self.assertEqual(operators("auto f = [value](Node* node, Value& other) { use(node, a * b); };"), ["*"])

    def test_a_subscript_that_starts_with_an_operator_is_no_capture_list(self) -> None:
        self.assertEqual(operators("void f() { handlers[-1](a * b, c & d); }"), ["*", "&"])

    def test_a_function_with_a_trailing_return_type_has_a_body_of_statements(self) -> None:
        self.assertEqual(operators("auto size() -> int { Node* node = first(); return count * 2; }"), ["*"])

    def test_a_subscript_after_a_subscript_is_no_capture_list(self) -> None:
        self.assertEqual(operators("void f() { grid[i][j](a * b, c & d); }"), ["*", "&"])

    def test_a_lambda_that_is_returned_declares_its_parameters(self) -> None:
        self.assertEqual(operators("auto f() { return [&](Node* node, Value& value) { use(node, a * b); }; }"), ["*"])

    def test_what_a_catch_clause_names_is_declared(self) -> None:
        self.assertEqual(operators("void f() { try { g(); } catch (Error& e) { h(a * b); } }"), ["*"])


class CastTest(unittest.TestCase):
    def test_what_follows_a_cast_to_a_pointer_is_its_operand(self) -> None:
        source = "void f() { p = (Bytef *)&stream; n = *(unsigned char **)*v; q = (char *)-1; }"
        self.assertEqual(operators(source), [])

    def test_what_follows_other_parentheses_is_an_operator(self) -> None:
        self.assertEqual(operators("void f() { q = (a) & b; r = (a * c) * d; s = (*p) - e; }"), ["&", "*", "*", "-"])


class DeclarationScopeTest(unittest.TestCase):
    def test_a_class_defined_in_a_function_body_holds_declarations(self) -> None:
        source = "void f() { struct Visitor { bool visit(Node& node, Other* other) { return a * b; } }; g(c & d); }"
        self.assertEqual(operators(source), ["*", "&"])

    def test_a_struct_that_is_initialized_in_a_function_body_holds_expressions(self) -> None:
        self.assertEqual(operators("void f() { struct Point p = { a * b, c & d }; }"), ["*", "&"])

    def test_a_return_type_and_the_type_of_a_member_are_no_operators(self) -> None:
        self.assertEqual(operators("Node* first(); struct S { Node* next; Node&& moved(); static S* instance; };"), [])

    def test_the_return_type_of_a_function_defined_outside_its_class_is_no_operator(self) -> None:
        self.assertEqual(operators("Node* List::first() { return head; } std::tm* Clock::now() { return 0; }"), [])

    def test_an_initializer_is_an_expression(self) -> None:
        self.assertEqual(operators("const int area = width * height; struct S { bool ok = a && b; };"), ["*", "&&"])

    def test_an_array_bound_and_a_template_argument_are_expressions(self) -> None:
        self.assertEqual(operators("int grid[rows * columns]; std::array<int, rows * columns> cells;"), ["*", "*"])

    def test_template_arguments_are_expressions_whatever_stands_before_them(self) -> None:
        self.assertEqual(operators("Buffer<rows * columns> cells;"), ["*"])

    def test_a_pointer_among_template_parameters_is_not_told_from_a_product(self) -> None:
        # Template arguments hold values and types alike, so nothing in them is read as a declaration.
        self.assertEqual(operators("template <Node* p = nullptr> struct S {};"), ["*"])

    def test_a_bracket_closes_one_list_of_template_arguments_and_not_those_around_it(self) -> None:
        self.assertEqual(operators("Outer<Inner<int>(a * b)> x; A<B<C<int>>(c * d)> y; Node* next;"), ["*", "*"])

    def test_a_declaration_follows_template_arguments(self) -> None:
        self.assertEqual(operators("std::vector<int> v; Node* next;"), [])

    def test_the_parameters_of_a_member_function_that_returns_a_template_declare(self) -> None:
        self.assertEqual(operators("struct S { std::vector<int> all(Node* first); };"), [])

    def test_a_class_named_among_template_arguments_leaves_them_open(self) -> None:
        self.assertEqual(operators("void f() { x = static_cast<struct S*>(p); Node* n = y; }"), [])

    def test_template_arguments_that_never_close_end_with_the_statement(self) -> None:
        self.assertEqual(operators("template < a; Node* b;"), [])

    def test_template_arguments_that_hold_a_statement_end_with_the_statement_they_are_in(self) -> None:
        source = "template <auto f = [](int n) { return n; }> struct S; Node* next;"
        self.assertEqual(operators(source), [">"])

    def test_a_product_after_a_braced_value_that_is_subscripted_is_an_expression(self) -> None:
        self.assertEqual(operators("int third = Table{1, 2, 3}[2] * scale;"), ["*"])

    def test_the_braces_of_a_class_that_an_alias_names_hold_declarations(self) -> None:
        self.assertEqual(operators("using List = struct { Node* next; };"), [])

    def test_the_braces_after_a_declared_name_hold_expressions(self) -> None:
        self.assertEqual(operators("Size size{width * Scale{2}};"), ["*"])

    def test_the_braces_of_a_namespace_end_what_was_read_before_them(self) -> None:
        self.assertEqual(operators("namespace a { } Area area{w * h};"), ["*"])

    def test_the_member_initializers_of_a_constructor_are_expressions(self) -> None:
        self.assertEqual(operators("S::S(Node* n) : area(w * h), ok(a && b) { n = 0; }"), ["*", "&&"])

    def test_the_braces_of_a_member_initializer_are_not_the_body_of_the_constructor(self) -> None:
        source = (
            "A::A() : first{}, second{b * c}, B<T>{d * e} { g(h * i); }\n"
            "A::A(Node& node, Node* next) : A() { use(j * k); }\n"
            "A& A::operator=(A&& other) { return *this; }\n"
        )
        self.assertEqual(operators(source), ["*", "*", "*", "*"])

    def test_the_width_of_a_bit_field_is_an_expression(self) -> None:
        self.assertEqual(operators("struct S { unsigned bits : a * b; };"), ["*"])

    def test_a_declaration_starts_after_an_access_specifier(self) -> None:
        self.assertEqual(operators("class S { public: Node* f(); protected: Node&& g(); private: Node* p; };"), [])

    def test_a_namespace_and_a_linkage_block_hold_declarations(self) -> None:
        source = 'namespace a::b { Node* f(Node* n); } extern "C" { Node* g(Node* n); } extern "C" Node* h(Node* n);'
        self.assertEqual(operators(source), [])

    def test_a_namespace_or_a_class_after_a_call_of_a_macro_holds_declarations(self) -> None:
        source = "DISABLE_WARNING(4244)\nnamespace a { Node* f(Node* n); }\nEXPORT(a) struct S { Node* p; };"
        self.assertEqual(operators(source), [])

    def test_a_class_holds_declarations_when_its_name_ends_in_template_arguments_with_parentheses(self) -> None:
        source = "template <typename E> struct index<E, enable_if<is_enum<E>() && ordered<E>()>> { E* begin(); };"
        self.assertNotIn("*", operators(source))

    def test_a_function_that_returns_a_struct_has_a_body_of_statements(self) -> None:
        self.assertEqual(
            operators("struct Node *make(void) { g(a * b); } struct S get() const { g(c * d); }"), ["*", "*"]
        )

    def test_a_struct_that_is_initialized_holds_expressions(self) -> None:
        self.assertEqual(operators("static const struct limits defaults = { g(a * b) };"), ["*"])

    def test_the_values_of_an_enumeration_are_expressions(self) -> None:
        self.assertEqual(
            operators("enum class Size { small = a * b, large = c * d }; enum { one = e * f };"), ["*", "*", "*"]
        )


class StatementTest(unittest.TestCase):
    def test_a_statement_that_starts_with_a_type_declares(self) -> None:
        source = (
            "void f() { Node* n = first; Node* m; const Node* c = n; std::tm* t = now(); Node** pp = &n; Node* b{n}; }"
        )
        self.assertEqual(operators(source), [])

    def test_a_statement_that_starts_with_a_type_declares_a_reference(self) -> None:
        self.assertEqual(operators("void f() { Node&& n = make(); static Node&& m = make(); }"), [])

    def test_a_qualifier_between_the_declarator_and_the_name_belongs_to_the_declaration(self) -> None:
        self.assertEqual(operators("void f() { Node* const n = first; Node* volatile* m = &n; }"), [])

    def test_a_number_after_the_operator_is_no_declared_name(self) -> None:
        self.assertEqual(operators("void f() { count * 2; }"), ["*"])

    def test_a_statement_starts_after_the_block_of_a_case_label(self) -> None:
        self.assertEqual(operators("void f() { switch (x) { case 1: { g(); } Node* n = y; } }"), [])

    def test_a_subscript_holds_expressions(self) -> None:
        self.assertEqual(operators("int f() { return grid[rows * Scale{2}]; }"), ["*"])

    def test_the_statements_of_a_body_go_on_after_a_subscript(self) -> None:
        self.assertEqual(operators("void f() { cells[0] = 1; g(a * b); Node* n = x; }"), ["*"])

    def test_a_source_that_ends_after_an_operator_declares_nothing_there(self) -> None:
        self.assertEqual(operators("void f() { a *"), [])

    def test_what_is_assigned_passed_or_returned_is_an_expression(self) -> None:
        self.assertEqual(operators("int f() { x = a * b; g(a * b); return a * b; }"), ["*", "*", "*"])

    def test_what_is_thrown_or_yielded_is_an_expression(self) -> None:
        source = "task f() { co_yield a * b; co_return c * d; throw e * g; }"
        self.assertEqual(operators(source), ["*", "*", "*"])

    def test_the_value_of_a_case_label_is_an_expression(self) -> None:
        self.assertEqual(operators("void f() { switch (x) { case a * b: break; } }"), ["*"])

    def test_a_statement_that_calls_what_follows_the_operator_is_an_expression(self) -> None:
        self.assertEqual(operators('void f() { ok && fail("x"); a * b(c); }'), ["&&", "*"])

    def test_a_statement_that_goes_on_after_the_second_name_is_an_expression(self) -> None:
        self.assertEqual(
            operators("void f() { a * b + c; a && b || c; a * b, c; a * b[0]; }"), ["*", "+", "&&", "||", "*", "*"]
        )

    def test_the_blocks_of_a_function_body_hold_statements(self) -> None:
        source = "void f() { if (ok) { Node* a = x; } else { Node* b = y; } do { Node* c = z; } while (ok); }"
        self.assertEqual(operators(source), [])

    def test_a_statement_starts_after_a_block_and_in_a_block_of_its_own(self) -> None:
        self.assertEqual(
            operators("void f() { { Node* a = x; } Node* b = y; try { Node* c = z; } catch (...) {} }"), []
        )

    def test_a_statement_starts_after_a_label_in_a_block_of_its_own(self) -> None:
        self.assertEqual(operators("void f() { switch (x) { default: { Node* a = y; } } }"), [])

    def test_the_braces_of_an_initializer_hold_expressions(self) -> None:
        source = "S f() { int v[] = {a * b}; S s{a * b}; g({a * b}); return {a * b}; }"
        self.assertEqual(operators(source), ["*", "*", "*", "*"])

    def test_the_braces_of_a_value_do_not_end_the_statement_they_are_in(self) -> None:
        self.assertEqual(operators("int f() { return Size{1}.width * b; }"), ["*"])

    def test_braces_in_the_braces_of_an_argument_hold_expressions(self) -> None:
        self.assertEqual(operators("void f() { CHECK({ { a * b; } }); }"), ["*"])

    def test_the_body_of_a_lambda_passed_as_an_argument_holds_statements(self) -> None:
        self.assertEqual(operators("void f() { each([&](int x) { Node* n = at(x); g(a * b); }); }"), ["*"])

    def test_the_body_of_a_function_holds_statements_whatever_its_parameters_default_to(self) -> None:
        self.assertEqual(operators("void f(int n = 0) { Node* a = x; g(a * b); }"), ["*"])


class ConditionTest(unittest.TestCase):
    def test_a_condition_that_starts_with_a_type_and_initializes_a_name_declares(self) -> None:
        source = (
            "void f() { for (const Node* n = first; n; n = n->next) {} for (Node* n : nodes) {} "
            "if (Node* n = next()) {} while (Node&& r = get()) {} switch (Kind* k{kind()}) {} for (Node* n; ;) {} }"
        )
        self.assertEqual(operators(source), [])

    def test_a_condition_that_computes_is_an_expression(self) -> None:
        source = "void f() { if (a * b) {} while (a * b > c) {} switch (a * b) {} if (a && b) {} }"
        self.assertEqual(operators(source), ["*", "*", ">", "*", "&&"])

    def test_what_follows_the_first_semicolon_of_a_for_statement_is_an_expression(self) -> None:
        self.assertEqual(operators("void f() { for (; a * b; c * d) {} }"), ["*", "*"])

    def test_the_statement_after_a_condition_starts_with_no_binary_operator(self) -> None:
        source = "void f() { if (ok) *out = 1; while (more) *p++ = 0; for (;;) *q = 2; switch (x) *r = 3; }"
        self.assertEqual(operators(source), ["++"])

    def test_a_product_of_what_parentheses_hold_is_an_expression(self) -> None:
        self.assertEqual(operators("void f() { x = (a + b) * c; y = g(a) * b; }"), ["+", "*", "*"])


class PreprocessorBranchTest(unittest.TestCase):
    def test_a_brace_that_each_branch_opens_is_opened_once(self) -> None:
        source = (
            "void f(int a) {\n#if FAST\n  if (a) {\n#else\n  if (!a) {\n#endif\n    g(a * b);\n  }\n}\n"
            "Node* h(Node* n);\n"
        )
        self.assertEqual(operators(source), ["!", "*"])

    def test_a_brace_that_each_branch_closes_is_closed_once(self) -> None:
        source = "void f() {\n  if (a) {\n#ifdef X\n  }\n#elif Y\n  }\n#else\n  }\n#endif\n  g(a * b);\n}\n"
        self.assertEqual(operators(source), ["*"])

    def test_a_choice_inside_a_branch_is_one_of_its_own(self) -> None:
        source = (
            "void f() {\n#if A\n#if B\n  if (a) {\n#else\n  if (b) {\n#endif\n#else\n  if (c) {\n#endif\n"
            "    g(a * b);\n  }\n}\nNode* h(Node* n);\n"
        )
        self.assertEqual(operators(source), ["*"])

    def test_a_branch_without_a_start_changes_nothing(self) -> None:
        self.assertEqual(operators("#else\n#endif\n#endif\nvoid f() { g(a * b); }\nNode* h(Node* n);\n"), ["*"])

    def test_a_bracket_that_closes_nothing_is_left_out(self) -> None:
        self.assertEqual(operators("} ) ] Node* f(Node* n) { g(a * b); }"), ["*"])


class OperatorFunctionTest(unittest.TestCase):
    def test_the_symbol_of_an_operator_function_is_part_of_its_name(self) -> None:
        source = (
            "struct S { S& operator=(S&& other); bool operator()(E&& a, E&& b) const; "
            "bool operator==(const S* other) const; S* operator[](S* at); operator F*() const; };"
        )
        self.assertEqual(operators(source), [])

    def test_the_brackets_of_the_call_and_subscript_operators_open_and_close_as_any_others(self) -> None:
        self.assertEqual(operators("void f() { x.operator()(); g(a * b); }"), ["*"])
        self.assertEqual(operators("void f() { y.operator[](0); g(a * b); }"), ["*"])

    def test_an_operator_function_has_a_body_of_statements(self) -> None:
        self.assertEqual(operators("S& S::operator=(S&& other) { g(a * b); Node* n = x; return *this; }"), ["*"])


class BlockTest(unittest.TestCase):
    def test_the_braces_of_a_function_of_a_lambda_and_of_a_condition_are_told_apart(self) -> None:
        source = "void f(int v) { if (v) { g(); } auto h = [](int w) { k(w); }; }"
        self.assertEqual(block_kinds(source), [BlockKind.FUNCTION, BlockKind.BLOCK, BlockKind.LAMBDA])


if __name__ == "__main__":
    unittest.main()
