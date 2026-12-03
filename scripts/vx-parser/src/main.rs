use proc_macro2::Span;
use std::io::{self, Read};
use std::ops::Range;
use std::str::FromStr;
use verus_syn::spanned::Spanned;
use verus_syn::visit::{self, Visit};
use verus_syn::{Block, Expr, FnMode, Item, MacroDelimiter, Signature, Stmt, UnOp};

fn emit(kind: &str, range: Range<usize>) {
    println!("{kind}\t{}\t{}", range.start, range.end);
}

#[derive(Default)]
struct Source {
    in_verus: bool,
    error: Option<verus_syn::Error>,
}

impl Source {
    fn function(&self, signature: &Signature, block: Option<&Block>) {
        let Some(block) = block.filter(|_| self.in_verus) else {
            return;
        };
        if let FnMode::Default | FnMode::Exec(_) | FnMode::Proof(_) = signature.mode {
            if let Some(clause) = &signature.spec.decreases {
                let name = signature.ident.span().byte_range().start;
                let range = clause.span().byte_range();
                let plain = clause.when.is_none()
                    && clause.via.is_none()
                    && !clause.decreases.exprs.exprs.is_empty();
                println!("decreases\t{name}\t{}\t{}\t{plain}", range.start, range.end);
            }
        }
        if matches!(signature.mode, FnMode::Default | FnMode::Exec(_)) {
            ExecBody.visit_block(block);
        }
    }
}

impl<'ast> Visit<'ast> for Source {
    fn visit_item_macro(&mut self, item: &'ast verus_syn::ItemMacro) {
        if item.ident.is_none()
            && item.mac.path.is_ident("verus")
            && matches!(item.mac.delimiter, MacroDelimiter::Brace(_))
        {
            match item.mac.parse_body::<verus_syn::File>() {
                Ok(file) => {
                    let was_in_verus = self.in_verus;
                    self.in_verus = true;
                    self.visit_file(&file);
                    self.in_verus = was_in_verus;
                }
                Err(error) => self.error = Some(error),
            }
        }
    }

    fn visit_item_fn(&mut self, item: &'ast verus_syn::ItemFn) {
        self.function(&item.sig, Some(&item.block));
    }

    fn visit_impl_item_fn(&mut self, item: &'ast verus_syn::ImplItemFn) {
        self.function(&item.sig, Some(&item.block));
    }

    fn visit_trait_item_fn(&mut self, item: &'ast verus_syn::TraitItemFn) {
        self.function(&item.sig, item.default.as_ref());
    }
}

struct ExecBody;

fn loop_spec<const N: usize>(clauses: [Option<Span>; N]) {
    let mut ranges = clauses.into_iter().flatten().map(|span| span.byte_range());
    if let Some(first) = ranges.next() {
        let range = ranges.fold(first, |a, b| a.start.min(b.start)..a.end.max(b.end));
        emit("loop_spec", range);
    }
}

impl<'ast> Visit<'ast> for ExecBody {
    fn visit_stmt(&mut self, stmt: &'ast Stmt) {
        match stmt {
            Stmt::Expr(Expr::Assert(_) | Expr::AssertForall(_), _) => {
                emit("assert", stmt.span().byte_range());
            }
            Stmt::Expr(Expr::Unary(expr), _) if matches!(expr.op, UnOp::Proof(_)) => {
                emit("proof_block", expr.span().byte_range());
            }
            Stmt::Expr(Expr::RevealHide(_), Some(_)) => emit("reveal", stmt.span().byte_range()),
            Stmt::Local(local) if local.ghost.is_some() || local.tracked.is_some() => {
                emit("ghost_let", local.span().byte_range());
            }
            Stmt::Item(Item::BroadcastUse(item)) => emit("broadcast_use", item.span().byte_range()),
            Stmt::Item(_) | Stmt::Macro(_) => {}
            _ => visit::visit_stmt(self, stmt),
        }
    }

    fn visit_expr_while(&mut self, expr: &'ast verus_syn::ExprWhile) {
        loop_spec([
            expr.invariant_except_break.as_ref().map(Spanned::span),
            expr.invariant.as_ref().map(Spanned::span),
            expr.invariant_ensures.as_ref().map(Spanned::span),
            expr.ensures.as_ref().map(Spanned::span),
            expr.decreases.as_ref().map(Spanned::span),
        ]);
        visit::visit_expr_while(self, expr);
    }

    fn visit_expr_for_loop(&mut self, expr: &'ast verus_syn::ExprForLoop) {
        loop_spec([
            expr.invariant_except_break.as_ref().map(Spanned::span),
            expr.invariant.as_ref().map(Spanned::span),
            expr.ensures.as_ref().map(Spanned::span),
            expr.decreases.as_ref().map(Spanned::span),
        ]);
        visit::visit_expr_for_loop(self, expr);
    }

    fn visit_expr_loop(&mut self, expr: &'ast verus_syn::ExprLoop) {
        loop_spec([
            expr.invariant_except_break.as_ref().map(Spanned::span),
            expr.invariant.as_ref().map(Spanned::span),
            expr.invariant_ensures.as_ref().map(Spanned::span),
            expr.ensures.as_ref().map(Spanned::span),
            expr.decreases.as_ref().map(Spanned::span),
        ]);
        visit::visit_expr_loop(self, expr);
    }
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut source = String::new();
    io::stdin().read_to_string(&mut source)?;
    // Parsing the original token stream preserves byte offsets into stdin.
    let tokens = proc_macro2::TokenStream::from_str(&source)?;
    let file: verus_syn::File = verus_syn::parse2(tokens)?;
    let mut visitor = Source::default();
    visitor.visit_file(&file);
    if let Some(error) = visitor.error {
        return Err(error.into());
    }
    Ok(())
}
