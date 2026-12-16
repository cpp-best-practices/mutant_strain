import unittest

from mutant_strain.statements import statement_sites


def changes(source: str, c_language: bool = False, assertions: tuple[str, ...] = ()) -> list[tuple[str, str, str]]:
    """The mutants of the statements of `source`: their class, what they replace and what replaces it."""
    return [
        (site.operator, site.original, site.replacement) for site in statement_sites(source, c_language, assertions)
    ]


def returns(source: str, c_language: bool = False) -> list[tuple[str, str]]:
    """What replaces each returned value of `source`."""
    return [
        (original, replacement) for operator, original, replacement in changes(source, c_language) if operator == "rvr"
    ]


def deletions(source: str, assertions: tuple[str, ...] = ()) -> list[str]:
    """The statements of `source` that are deleted, and the bodies, by their first line."""
    return [original for operator, original, _ in changes(source, assertions=assertions) if operator == "sdl"]


class ReturnValueTest(unittest.TestCase):
    """A returned value is replaced by one that differs from it, chosen by the type that the function returns."""

    def test_a_truth_value_is_negated(self) -> None:
        self.assertEqual(returns("bool f(int a) { return a > 1; }"), [("a > 1", "!(a > 1)")])

    def test_a_literal_truth_value_is_the_other_one(self) -> None:
        self.assertEqual(
            returns("bool f() { return true; } bool g() { return false; }"), [("true", "false"), ("false", "true")]
        )

    def test_a_number_is_one_where_it_was_zero_and_zero_elsewhere(self) -> None:
        source = "int f(int x) { return x * 2; } unsigned long g() { return 0; } double h() { return 1.5; }"
        self.assertEqual(returns(source), [("x * 2", "(x * 2) == 0"), ("0", "(0) == 0"), ("1.5", "(1.5) == 0")])

    def test_a_standard_integer_type_is_a_number(self) -> None:
        source = "size_t f() { return n; } std::size_t g() { return m; } static inline uint8_t h() { return k; }"
        self.assertEqual(returns(source), [("n", "(n) == 0"), ("m", "(m) == 0"), ("k", "(k) == 0")])

    def test_a_pointer_is_null_after_it_is_computed_so_that_what_it_uses_stays_used(self) -> None:
        source = 'const char* f() { return "x"; } Node *g(Node* n) { return n->next; }'
        self.assertEqual(
            returns(source), [('"x"', '((void)("x"), nullptr)'), ("n->next", "((void)(n->next), nullptr)")]
        )

    def test_a_pointer_is_null_in_c_without_nullptr(self) -> None:
        self.assertEqual(
            returns("char *f(char *s) { return s + 1; }", c_language=True), [("s + 1", "((void)(s + 1), (void *)0)")]
        )

    def test_a_null_pointer_stays(self) -> None:
        self.assertEqual(returns("int* f() { return nullptr; } int* g() { return NULL; } int* h() { return 0; }"), [])

    def test_a_value_of_a_named_type_has_no_mutant(self) -> None:
        source = "std::string f() { return s; } XMLError g() { return XML_SUCCESS; } Point h() { return {1, 2}; }"
        self.assertEqual(returns(source), [])

    def test_a_reference_has_no_mutant(self) -> None:
        self.assertEqual(returns("int& f(int& x) { return x; } const T&& g() { return t; }"), [])

    def test_a_deduced_type_has_no_mutant_unless_it_is_written_after_the_parameters(self) -> None:
        source = "auto f() { return 1; } auto g(int x) -> bool { return x > 0; } auto h() -> int* { return p; }"
        self.assertEqual(returns(source), [("x > 0", "!(x > 0)"), ("p", "((void)(p), nullptr)")])

    def test_a_member_function_and_a_template_have_the_type_before_their_name(self) -> None:
        source = (
            "bool Node::empty() const { return size == 0; }\n"
            "template <typename T> bool positive(T t) { return t > 0; }\n"
            "struct S { int get() const noexcept { return value; } };\n"
        )
        self.assertEqual(
            returns(source), [("size == 0", "!(size == 0)"), ("t > 0", "!(t > 0)"), ("value", "(value) == 0")]
        )

    def test_a_member_of_a_class_template_and_a_specialization_have_the_type_before_their_name(self) -> None:
        source = (
            "template <typename M> bool sink<M>::should(int a) { return a > 1; }\n"
            "template <> bool convert<bool>::decode(int b) { return b; }\n"
            "template <> constexpr auto bits<int128>() -> int { return 128; }\n"
        )
        self.assertEqual(returns(source), [("a > 1", "!(a > 1)"), ("b", "!(b)"), ("128", "(128) == 0")])

    def test_a_specifier_after_the_type_is_no_type(self) -> None:
        self.assertEqual(returns("static bool inline digit(int c) { return c < 10; }"), [("c < 10", "!(c < 10)")])

    def test_a_return_after_else_has_a_mutant(self) -> None:
        self.assertEqual(
            returns("bool f(int a) { if (a) g(); else return false; return true; }"),
            [("false", "true"), ("true", "false")],
        )

    def test_the_macros_and_specifiers_before_a_name_are_no_type(self) -> None:
        source = "static constexpr int f() { return 1; } int ZEXPORT g(int a) { return a; } FMT_CONSTEXPR bool h() { return k; }"
        self.assertEqual(returns(source), [("1", "(1) == 0"), ("a", "(a) == 0"), ("k", "!(k)")])

    def test_an_operator_function_has_its_type_before_operator(self) -> None:
        source = (
            "bool operator==(const P& a, const P& b) { return a.x == b.x; } bool P::operator()(int i) { return i; }"
        )
        self.assertEqual(returns(source), [("a.x == b.x", "!(a.x == b.x)"), ("i", "!(i)")])

    def test_a_conversion_function_returns_the_type_that_it_names(self) -> None:
        self.assertEqual(returns("struct P { explicit operator bool() const { return ok; } };"), [("ok", "!(ok)")])

    def test_a_conversion_function_defined_outside_its_class_returns_the_type_that_it_names(self) -> None:
        source = (
            "Widget::operator bool() const { return ok; } template <typename T> Box<T>::operator int() { return n; }"
        )
        self.assertEqual(returns(source), [("ok", "!(ok)"), ("n", "(n) == 0")])

    def test_operator_new_returns_the_pointer_before_its_name(self) -> None:
        self.assertEqual(
            returns("void* operator new(std::size_t n) { return malloc(n); }"),
            [("malloc(n)", "((void)(malloc(n)), nullptr)")],
        )

    def test_an_operator_function_does_not_name_the_function_after_it(self) -> None:
        source = "bool operator<(A a, A b) { return a.x < b.x; } bool empty() { return n == 0; }"
        self.assertEqual(returns(source), [("a.x < b.x", "!(a.x < b.x)"), ("n == 0", "!(n == 0)")])

    def test_a_member_of_a_class_template_has_its_type_before_the_arguments_of_the_class(self) -> None:
        source = (
            "bool Outer<Inner<int>>::empty() { return n == 0; } bool Pair<unsigned int>::empty() { return m == 0; }"
        )
        self.assertEqual(returns(source), [("n == 0", "!(n == 0)"), ("m == 0", "!(m == 0)")])

    def test_template_arguments_that_close_apart_after_others_close_those_of_the_class(self) -> None:
        source = "std::vector<int> values;\nbool Outer<Inner<int> >::ready() { return ok; }"
        self.assertEqual(returns(source), [("ok", "!(ok)")])

    def test_the_parentheses_of_an_attribute_before_the_type_hold_no_parameters(self) -> None:
        source = "__declspec(dllexport) int f() { return 1; } __attribute__((cold)) bool g(int v) { return v > 0; }"
        self.assertEqual(returns(source), [("1", "(1) == 0"), ("v > 0", "!(v > 0)")])

    def test_the_parentheses_of_noexcept_after_the_parameters_hold_no_parameters(self) -> None:
        self.assertEqual(returns("int f(int v) noexcept(true) { return v; }"), [("v", "(v) == 0")])

    def test_a_type_that_decltype_names_is_the_type_before_the_name(self) -> None:
        self.assertEqual(
            returns("int value; decltype(value)* f() { return &value; }"), [("&value", "((void)(&value), nullptr)")]
        )

    def test_a_return_in_a_block_of_a_function_has_a_mutant(self) -> None:
        self.assertEqual(
            returns("int f(int x) { if (x > 0) { return x; } return 0; }"), [("x", "(x) == 0"), ("0", "(0) == 0")]
        )

    def test_a_return_after_a_lambda_in_a_function_has_a_mutant(self) -> None:
        source = "int f(int x) { auto g = [](int y) { return y; }; if (x) { return x; } return 0; }"
        self.assertEqual(returns(source), [("x", "(x) == 0"), ("0", "(0) == 0")])

    def test_a_return_in_a_function_that_the_source_does_not_close_has_a_mutant(self) -> None:
        self.assertEqual(returns("int f(int x) { if (x) { return x; }"), [("x", "(x) == 0")])

    def test_what_a_lambda_returns_has_no_mutant(self) -> None:
        source = "int f() { auto twice = [](int x) { return x * 2; }; return twice(3); }"
        self.assertEqual(returns(source), [("twice(3)", "(twice(3)) == 0")])

    def test_a_value_over_more_than_one_line_has_no_mutant(self) -> None:
        self.assertEqual(returns("bool f(int a, int b) {\n  return a > 1 &&\n         b > 2;\n}\n"), [])

    def test_a_return_without_a_value_has_no_mutant(self) -> None:
        self.assertEqual(returns("void f(int* p) { if (p == nullptr) { return; } *p = 1; }"), [])

    def test_a_constructor_has_no_value_to_return(self) -> None:
        self.assertEqual(returns("struct S { S() { return; } };"), [])

    def test_a_return_outside_a_function_body_is_none(self) -> None:
        self.assertEqual(returns("return a < b;"), [])


class StatementDeletionTest(unittest.TestCase):
    """A statement that calls or assigns is skipped where it stands among the statements of a function."""

    def test_a_statement_is_skipped_by_a_condition_that_never_holds(self) -> None:
        self.assertEqual(
            changes("void f(int* p) { *p = 1; g(p); }")[1:],
            [("sdl", "*p = 1;", "if (false) { *p = 1; }"), ("sdl", "g(p);", "if (false) { g(p); }")],
        )

    def test_in_c_the_condition_is_zero(self) -> None:
        self.assertEqual(
            changes("int f(int* p) { *p = 1; return 0; }", c_language=True)[0], ("sdl", "*p = 1;", "if (0) { *p = 1; }")
        )

    def test_a_call_and_an_assignment_are_deleted(self) -> None:
        source = "int f(int* p) { *p = 1; g(p); s.x += 2; a.b(c).d(); return *p; }"
        self.assertEqual(deletions(source), ["*p = 1;", "g(p);", "s.x += 2;", "a.b(c).d();"])

    def test_a_declaration_is_not_deleted(self) -> None:
        source = (
            "int f(int* p) { int x = 1; const int y = 2; auto z = g(); Node* n = p; Node& r = *n; "
            "std::vector<int> v(3); Foo bar(baz); static int s; return x; }"
        )
        self.assertEqual(deletions(source), [])

    def test_a_step_is_not_deleted_as_it_has_a_mutant_of_its_own(self) -> None:
        self.assertEqual(deletions("int f(int i) { ++i; i--; return i; }"), [])

    def test_an_assignment_of_a_value_that_steps_is_deleted(self) -> None:
        self.assertEqual(deletions("int f(const char* p) { c = *p++; return c; }"), ["c = *p++;"])

    def test_a_statement_that_starts_with_a_parenthesis_is_deleted_unless_it_casts_to_void(self) -> None:
        self.assertEqual(
            deletions("int f(int* p) { (*settings)[k] = v; (*fp)(p); (void)p; return 0; }"),
            ["(*settings)[k] = v;", "(*fp)(p);"],
        )

    def test_a_lambda_that_is_called_where_it_is_written_is_part_of_its_statement(self) -> None:
        self.assertEqual(deletions("int f(int n) { g(); return [](int m) { h(m); return m; }(n); }"), ["g();", "h(m);"])

    def test_a_lambda_that_is_assigned_is_part_of_its_statement(self) -> None:
        source = "void f() { on = [](int v) { work(v); }; } namespace n { void g() { off = [](int v) { stop(v); }; } }"
        self.assertEqual(
            deletions(source), ["on = [](int v) { work(v); };", "work(v);", "off = [](int v) { stop(v); };", "stop(v);"]
        )

    def test_a_condition_between_two_values_is_part_of_its_statement(self) -> None:
        self.assertEqual(deletions("void f() { x = ready ? 1 : 2; }"), ["x = ready ? 1 : 2;"])

    def test_a_statement_that_ends_with_a_block_is_not_deleted(self) -> None:
        self.assertEqual(deletions("void f() { FOR_EACH(item) { work(item); } }"), ["{", "work(item);"])

    def test_a_call_after_a_subscript_or_template_arguments_or_a_global_name_is_deleted(self) -> None:
        self.assertEqual(
            deletions("void f() { handlers[i](event); process<int>(value); ::free(p); }"),
            ["{", "handlers[i](event);", "process<int>(value);", "::free(p);"],
        )

    def test_a_value_that_reads_as_a_type_and_a_name_after_an_operator_is_deleted(self) -> None:
        self.assertEqual(
            deletions("void f() { out << sizeof value; ok = not done; }"),
            ["{", "out << sizeof value;", "ok = not done;"],
        )

    def test_a_statement_that_neither_calls_assigns_steps_nor_streams_is_not_deleted(self) -> None:
        source = "int f(int* p) { (n); x.y; *p; p->q; out << p; in >> *p; return 0; }"
        self.assertEqual(deletions(source), ["out << p;", "in >> *p;"])

    def test_a_cast_to_void_is_deleted_only_when_what_it_casts_calls_or_assigns(self) -> None:
        source = (
            "int f(int* p) { (void)p; (void)g(p); static_cast<void>(p); static_cast<void>(g(p)); "
            "(void)(*p = 1); static_cast<void>(p->size); return 0; }"
        )
        self.assertEqual(deletions(source), ["(void)g(p);", "static_cast<void>(g(p));", "(void)(*p = 1);"])

    def test_a_cast_to_void_of_what_parentheses_hold_is_not_deleted(self) -> None:
        self.assertEqual(deletions("void f(int x) { g(); (void)(x); }"), ["{", "g();"])

    def test_a_cast_to_void_of_a_value_that_steps_is_deleted(self) -> None:
        self.assertEqual(deletions("void f() { (void)values[index++]; }"), ["(void)values[index++];"])

    def test_the_statement_of_a_condition_without_braces_is_not_deleted(self) -> None:
        source = "int f(int a) { if (a) g(); else h(); while (a) a = k(); for (;;) m(); if (a) { n(); } return a; }"
        self.assertEqual(deletions(source), ["n();"])

    def test_a_statement_after_a_label_is_deleted(self) -> None:
        source = (
            "int f(int a) { switch (a) { case 1: g(); break; case X::Y: h(); default: k(); } done: m(); return a; }"
        )
        self.assertEqual(deletions(source), ["g();", "h();", "k();", "m();"])

    def test_a_call_of_an_assertion_is_not_deleted(self) -> None:
        source = "int f(int a) { assert(a > 0); TIXMLASSERT(a); g(a); return a; }"
        self.assertEqual(deletions(source, assertions=("assert", "*ASSERT*")), ["g(a);"])

    def test_a_call_of_a_qualified_assertion_is_not_deleted(self) -> None:
        source = "void f(int a) { testing::check(a); ns::sub::verify(a); g(a); }"
        self.assertEqual(deletions(source, assertions=("testing::check", "ns::sub::verify")), ["{", "g(a);"])

    def test_what_a_keyword_starts_is_not_deleted(self) -> None:
        source = "int f(int* p) { delete p; throw E(); static_assert(N > 0); (void)p; p; goto end; end: return 0; }"
        self.assertEqual(deletions(source), [])

    def test_a_statement_over_more_than_one_line_is_not_deleted(self) -> None:
        self.assertEqual(deletions("int f(int a) {\n  g(a,\n    a);\n  return a;\n}\n"), [])

    def test_what_stands_outside_a_function_body_is_not_deleted(self) -> None:
        self.assertEqual(deletions("FMT_BEGIN_NAMESPACE(x); struct S { int a = f(); }; x = 1;"), [])

    def test_a_statement_in_a_lambda_is_deleted(self) -> None:
        self.assertEqual(
            deletions("int f() { each(v, [](int& x) { x = 0; }); return 0; }"),
            ["each(v, [](int& x) { x = 0; });", "x = 0;"],
        )


class BodyTest(unittest.TestCase):
    """The body of a function that returns nothing returns at once, when it holds more than one statement."""

    def test_the_body_of_a_function_that_returns_nothing_returns_at_once(self) -> None:
        [site] = [
            site
            for site in statement_sites("void f(int* p)\n{\n  *p = 1;\n  g(p);\n}\n", False, ())
            if site.original == "{"
        ]
        self.assertEqual((site.operator, site.replacement, site.line, site.reached), ("sdl", "{ return;", 2, 1))

    def test_the_body_of_a_function_that_never_returns_is_not_left(self) -> None:
        source = (
            "[[noreturn]] void f(int c) { report(c); abort(); }\n"
            "JSONCPP_NORETURN void g(int c) { report(c); abort(); }\n"
            "_Noreturn void h(int c) { report(c); abort(); }\n"
            "__attribute__((noreturn)) static void k(int c) { report(c); abort(); }\n"
        )
        self.assertEqual(deletions(source), ["report(c);", "abort();"] * 4)

    def test_only_the_body_of_a_function_that_never_returns_is_not_left(self) -> None:
        source = "void before() { a(); b(); } [[noreturn]] void fail() { abort(); } void after() { a(); b(); }"
        self.assertEqual(deletions(source), ["{", "a();", "b();", "abort();", "{", "a();", "b();"])

    def test_a_body_after_one_of_one_statement_returns_at_once(self) -> None:
        self.assertEqual(deletions("void one() { a(); } void two() { a(); b(); }"), ["a();", "{", "a();", "b();"])

    def test_a_body_without_statements_returns_at_once(self) -> None:
        self.assertEqual(deletions("void f() { LOCKED(work) }"), ["{"])

    def test_the_body_of_a_function_with_an_attribute_before_its_type_returns_at_once(self) -> None:
        self.assertEqual(deletions("__attribute__((cold)) void f(int* p) { *p = 1; g(p); }"), ["{", "*p = 1;", "g(p);"])

    def test_operator_delete_returns_at_once(self) -> None:
        self.assertEqual(
            deletions("void operator delete(void* p) noexcept { free(p); count(); }"), ["{", "free(p);", "count();"]
        )

    def test_a_body_after_what_is_no_declaration_stays(self) -> None:
        self.assertEqual(deletions("obj.method() { a(); b(); } (f)() { a(); b(); }"), ["a();", "b();"] * 2)

    def test_a_body_that_holds_one_statement_is_that_statement_deleted(self) -> None:
        self.assertEqual(deletions("void f(int* p) { *p = 1; }"), ["*p = 1;"])

    def test_a_body_of_one_statement_that_is_not_deleted_returns_at_once(self) -> None:
        self.assertEqual(deletions("void f(int* p) { if (p) { *p = 1; } }"), ["{", "*p = 1;"])

    def test_an_empty_body_and_one_that_returns_first_stay_and_a_body_after_them_returns_at_once(self) -> None:
        self.assertEqual(
            deletions("void f() {} void g() { return; h(); } void after() { a(); b(); }"), ["h();", "{", "a();", "b();"]
        )

    def test_the_body_of_a_function_whose_type_follows_its_parameters_returns_at_once(self) -> None:
        self.assertEqual(deletions("auto f(int* p) -> void { *p = 1; g(p); }"), ["{", "*p = 1;", "g(p);"])

    def test_a_member_function_body_returns_at_once(self) -> None:
        self.assertEqual(
            deletions("struct S { void put(int v) { value = v; done(); } int value; };"), ["{", "value = v;", "done();"]
        )

    def test_the_body_of_a_function_that_returns_a_value_or_of_a_constructor_stays(self) -> None:
        self.assertEqual(
            deletions("int f() { g(); h(); return 1; } struct S { S() { g(); h(); } }; void after() { a(); b(); }"),
            ["g();", "h();", "g();", "h();", "{", "a();", "b();"],
        )


class PlaceTest(unittest.TestCase):
    """Where a site stands in the source."""

    def test_a_site_has_the_line_column_and_offset_of_what_it_replaces(self) -> None:
        source = "bool f(int a)\n{\n  return a > 1;\n}\n"
        [site] = statement_sites(source, False, ())
        self.assertEqual((site.line, site.column, site.offset, site.reached), (3, 10, source.index("a > 1"), 3))

    def test_what_a_site_replaces_is_the_text_of_the_source_with_its_comments(self) -> None:
        self.assertEqual(deletions("int f(int a) { g(a /* twice */,\ta); return a; }"), ["g(a /* twice */,\ta);"])

    def test_a_site_after_a_wide_character_is_counted_in_characters(self) -> None:
        source = 'bool f(int a) { s = "é"; return a; }'
        [_, site] = statement_sites(source, False, ())
        self.assertEqual(
            (site.original, site.column, site.offset), ("a", source.index("a; }") + 1, source.index("a; }"))
        )


if __name__ == "__main__":
    unittest.main()
