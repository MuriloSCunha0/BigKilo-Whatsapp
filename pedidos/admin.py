import json

from django import forms
from django.contrib import admin
from django.db.models import Sum
from django.utils import timezone
from django.utils.html import escape, format_html
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, TabularInline
from unfold.decorators import display

from cardapio.models import DIAS_SEMANA
from config.admin_mixins import LocalizedAdminMixin, LocalizedInlineMixin

from .models import (
    PontoLojista,
    AreaEntrega,
    Cliente,
    Encomenda,
    EncomendaNatal,
    ConfiguracaoLoja,
    FLUXO_ETAPAS,
    VARIAVEIS_DESC,
    ChaveMensagem,
    ItemAcompanhamento,
    ItemPedido,
    LogMensagem,
    MensagemCliente,
    Pedido,
    PerfilFluxo,
    PromocaoExclusiva,
    SessaoBot,
    mensagem,
)

_CHAVE_LABEL = dict(ChaveMensagem.choices)


def _moeda(valor):
    return f"R$ {valor:.2f}".replace(".", ",")


# ===================== Configuração da loja (singleton) =====================
class ConfiguracaoLojaForm(forms.ModelForm):
    dias_funcionamento = forms.MultipleChoiceField(
        choices=DIAS_SEMANA, required=False, widget=forms.CheckboxSelectMultiple,
        label=_("Dias de funcionamento"), help_text=_("Nenhum marcado = todos os dias."),
    )

    class Meta:
        model = ConfiguracaoLoja
        exclude = ("mensagem_abertura", "area_atendimento_texto")

    def clean_dias_funcionamento(self):
        return [int(d) for d in self.cleaned_data.get("dias_funcionamento", [])]


@admin.register(ConfiguracaoLoja)
class ConfiguracaoLojaAdmin(LocalizedAdminMixin, ModelAdmin):
    form = ConfiguracaoLojaForm
    readonly_fields = ("link_mensagens", "link_cozinha")
    fieldsets = (
        (_("Identidade"), {"fields": ("nome_loja", "slogan", "whatsapp_atendimento")}),
        (_("Modo Cozinha"), {
            "fields": ("link_cozinha",),
            "description": _("Link para a cozinha marcar o que acabou sem precisar de senha. "
                             "Abra no celular da loja e use 'Adicionar à tela de início'."),
        }),
        (_("Mensagens do WhatsApp"), {
            "fields": ("link_mensagens",),
            "description": _("A saudação e os textos do bot ficam em Fluxos de mensagem — não nesta tela."),
        }),
        (_("Preços — Refeição completa"), {
            "fields": (
                ("completa_300", "lim_acomp_300", "lim_prot_300"),
                ("completa_500", "lim_acomp_500", "lim_prot_500"),
                ("completa_700", "lim_acomp_700", "lim_prot_700"),
                ("completa_1000", "lim_acomp_1000", "lim_prot_1000"),
            ),
            "description": _("Preço do prato montado por tamanho e quantos acompanhamentos/proteínas "
                             "cada tamanho permite. Vale para todas as proteínas."),
        }),
        (_("Preços — Só proteína"), {
            "fields": (
                ("proteina_300", "proteina_500"),
                ("proteina_700", "proteina_1000"),
            ),
            "description": _("Preço padrão da proteína sozinha por tamanho. Uma carne específica pode ter "
                             "preço próprio em Produtos (campo 'Preço por kg')."),
        }),
        (_("Preços — Só guarnição"), {
            "fields": (
                ("guarnicao_700", "guarnicao_1000"),
            ),
            "description": _("Preço padrão das grandes porções de guarnição (700g e 1kg)."),
        }),
        (_("Entrega"), {
            "fields": ("taxa_entrega",),
            "description": _("Taxa somada ao Pix do cliente — o restaurante repassa ao entregador."),
        }),
        (_("Pagamento e impressão"), {
            "fields": ("chave_pix", "imprimir_ao_fechar"),
            "description": _("A chave Pix gera o 'copia e cola' com o valor do pedido. "
                             "'Imprimir ao fechar' manda a comanda pra cozinha assim que o cliente fecha o pedido."),
        }),
        (_("Funcionamento"), {"fields": ("dias_funcionamento", "hora_abertura", "hora_fechamento",
                                         "lojista_entrega_ate")}),
        (_("Quentinha do lojista"), {
            "fields": ("quentinha_inclui", "quentinha_saladas"),
            "description": _("O que a quentinha acompanha e quais saladas o lojista escolhe. "
                             "Use saladas que já existem no cardápio: assim, salada marcada "
                             "como esgotada no Modo Cozinha some daqui sozinha."),
        }),
        (_("Delivery fechado"), {
            "fields": (("bot_pausado", "pausado_lojista"), "mensagem_pausa",
                       "link_ifood", "oferecer_ifood"),
            "description": _("Os dois canais fecham separado: pode faltar entregador para a rua e "
                             "o shopping continuar sendo atendido a pé. Quem estiver no canal "
                             "fechado recebe só o aviso abaixo, com o link do iFood se houver. "
                             "Dá para abrir e fechar também pelo Modo Cozinha."),
        }),
        (_("Natal e Ano Novo"), {
            "fields": ("ceia_natal_ativa", "ceia_natal_ate", "foto_ceia",
                       "ceia_datas_retirada", "ceia_horarios", "ceia_sinal"),
            "description": _("A opção \"🎄 Natal e Ano Novo\" aparece no menu do cliente até a data "
                             "abaixo. Quem toca recebe a arte, monta a encomenda item a item, escolhe "
                             "data e horário de retirada e paga só o sinal (Pix ou na loja). Tudo cai "
                             "em Encomendas de Natal e Ano Novo. A arte vem de Cardápio → Fotos do cardápio."),
        }),
    )

    @display(description=_("Editar mensagens do bot"))
    @admin.display(description="Link da cozinha")
    def link_cozinha(self, obj):
        """O link inteiro, para copiar e abrir no celular da loja."""
        url = obj.link_cozinha if obj and obj.pk else ""
        if not url:
            return "Salve a configuração uma vez para o link nascer."
        return format_html(
            '<a href="{}" target="_blank" rel="noopener" style="background:#d97706;color:#fff;'
            'border-radius:8px;padding:.45rem .9rem;text-decoration:none;">Abrir Modo Cozinha</a>'
            '<div style="margin-top:.6rem;font-family:ui-monospace,monospace;font-size:.8rem;'
            'word-break:break-all;background:#f3f4f6;color:#111827;padding:.6rem;border-radius:8px;">{}</div>'
            '<div style="color:#6b7280;font-size:.85rem;margin-top:.4rem;">'
            'Quem tem este link marca pratos como esgotados sem senha. Para trocá-lo, '
            'apague o campo “Link do Modo Cozinha” pelo shell e salve — sai um novo e o antigo para de valer.'
            '</div>',
            url, url,
        )

    def link_mensagens(self, obj):
        return format_html(
            '<a class="button" style="background:#d97706;color:#fff;border-radius:8px;padding:.45rem .9rem;'
            'text-decoration:none;" href="/admin/pedidos/perfilfluxo/">Abrir Fluxos de mensagem</a> '
            '<span style="color:#6b7280;font-size:.85rem;margin-left:.5rem;">'
            'Edite saudação, área de atendimento, confirmação de pagamento etc.</span>'
        )

    def has_add_permission(self, request):
        return not ConfiguracaoLoja.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        # Singleton: vai direto para a edição do registro único.
        from django.shortcuts import redirect
        obj = ConfiguracaoLoja.get()
        return redirect("admin:pedidos_configuracaoloja_change", obj.pk)


@admin.register(Encomenda)
class EncomendaAdmin(ModelAdmin):
    """Lista de quem pediu encomenda e ainda espera contato."""

    list_display = ("quando", "quem", "telefone_link", "status", "ver_conversa", "responder")
    list_display_links = ("quando",)
    change_list_template = "admin/pedidos/encomenda/change_list.html"
    change_form_template = "admin/pedidos/encomenda/change_form.html"
    list_filter = ("status", "criado_em")
    search_fields = ("cliente__nome_whatsapp", "cliente__telefone", "observacoes")
    list_editable = ("status",)
    readonly_fields = ("cliente", "criado_em", "responder", "ver_conversa")
    fields = ("cliente", "criado_em", "status", "responder", "ver_conversa",
              "observacoes", "atendido_em")
    date_hierarchy = "criado_em"

    def has_add_permission(self, request):
        return False        # nasce pelo bot, nao na mao

    @admin.display(description="Pedida em", ordering="criado_em")
    def quando(self, obj):
        return timezone.localtime(obj.criado_em).strftime("%d/%m/%Y %H:%M")

    @admin.display(description="Cliente", ordering="cliente__nome_whatsapp")
    def quem(self, obj):
        return obj.cliente.nome_whatsapp or "(sem nome)"

    @admin.display(description="WhatsApp")
    def telefone_link(self, obj):
        return obj.cliente.telefone

    @admin.display(description="Conversa")
    def ver_conversa(self, obj):
        """Abre o historico do WhatsApp num modal, sem sair da tela."""
        return format_html(
            '<button type="button" class="bg-green-600 text-white px-3 py-1 rounded '
            'font-semibold" onclick="ecAbrirConversa({}, {})">&#128172; Ver conversa</button>',
            json.dumps("".join(c for c in obj.cliente.telefone if c.isdigit())),
            json.dumps(obj.link_whatsapp),
        )

    @admin.display(description="Responder")
    def responder(self, obj):
        return format_html(
            '<a class="bg-primary-600 text-white px-3 py-1 rounded" '
            'href="{}" target="_blank" rel="noopener">Abrir no WhatsApp</a>',
            obj.link_whatsapp,
        )


@admin.register(PontoLojista)
class PontoLojistaAdmin(ModelAdmin):
    """Shoppings para onde o restaurante entrega direto nas lojas."""

    list_display = ("nome", "endereco", "taxa_entrega", "ativo", "ordem")
    list_editable = ("taxa_entrega", "ativo", "ordem")
    list_display_links = ("nome",)


@admin.register(AreaEntrega)
class AreaEntregaAdmin(ModelAdmin):
    change_list_template = "admin/pedidos/areaentrega/change_list.html"
    list_display = ("bairro", "cep_inicio", "cep_fim", "ativo")
    list_editable = ("ativo",)
    list_filter = ("ativo",)
    search_fields = ("bairro", "cep_inicio", "cep_fim")


class MensagemClienteInline(TabularInline):
    model = MensagemCliente
    extra = 0
    fields = ("chave", "texto")
    verbose_name_plural = "Mensagens personalizadas (sobrescrevem a padrão para este contato)"


class PromocaoExclusivaInline(LocalizedInlineMixin, TabularInline):
    model = PromocaoExclusiva
    extra = 0
    autocomplete_fields = ("produto",)
    fields = ("produto", "desconto_percentual", "mensagem", "data_inicio", "data_fim", "ativo")
    verbose_name_plural = "Promoções exclusivas deste contato"


@admin.register(Cliente)
class ClienteAdmin(ModelAdmin):
    list_display = ("nome_whatsapp", "telefone", "tem_personalizacao", "criado_em")
    search_fields = ("nome_whatsapp", "telefone")
    inlines = [PromocaoExclusivaInline]
    # Nome e telefone vêm do WhatsApp -> somente leitura.
    readonly_fields = ("nome_whatsapp", "telefone", "criado_em", "qtd_pedidos", "total_gasto", "ultimo_pedido", "personalizar_mensagens", "mensagens_efetivas")
    fieldsets = (
        (_("Contato (vem do WhatsApp)"), {
            "fields": (("nome_whatsapp", "telefone"), "criado_em"),
            "description": _("Estes dados são preenchidos automaticamente e não podem ser editados aqui."),
        }),
        (_("Resumo"), {"fields": (("qtd_pedidos", "total_gasto", "ultimo_pedido"),)}),
        (_("Mensagens deste contato"), {
            "fields": ("personalizar_mensagens", "mensagens_efetivas"),
            "description": _("O que o bot fala com ele hoje. Clique em 'Personalizar mensagens' para editar só para este contato (com proteção das variáveis)."),
        }),
    )

    def has_add_permission(self, request):
        # Clientes são criados automaticamente quando chamam no WhatsApp.
        return False

    @display(description=_("Personalizado"), boolean=True)
    def tem_personalizacao(self, obj):
        return obj.mensagens.exists() or obj.promocoes.exists()

    @display(description=_("Pedidos"))
    def qtd_pedidos(self, obj):
        return obj.pedidos.count()

    @display(description=_("Total gasto"))
    def total_gasto(self, obj):
        total = obj.pedidos.filter(status=Pedido.Status.CONCLUIDO).aggregate(t=Sum("valor_total"))["t"]
        return _moeda(total or 0)

    @display(description=_("Último pedido"))
    def ultimo_pedido(self, obj):
        p = obj.pedidos.order_by("-criado_em").first()
        return p.criado_em.strftime("%d/%m/%Y %H:%M") if p else "—"

    @display(description=_("Editar"))
    def personalizar_mensagens(self, obj):
        return format_html(
            '<a class="button" style="background:#d97706;color:#fff;border-radius:8px;padding:.4rem .9rem;'
            'text-decoration:none;" href="/pedidos/contato/{}/mensagens/">✏️ Personalizar mensagens deste contato</a>',
            obj.id,
        )

    @display(description=_("Mensagens efetivas"))
    def mensagens_efetivas(self, obj):
        chip = ('<span style="font-family:monospace;background:#fef3c7;color:#92400e;'
                'border:1px solid #fcd34d;border-radius:5px;padding:0 .3rem;">{}</span>')
        linhas = []
        for chave, _quando in FLUXO_ETAPAS:
            texto = mensagem(chave, obj, bairro="{bairro}")
            safe = escape(texto)
            for tok in VARIAVEIS_DESC:  # realça as variáveis (ex.: {bairro})
                safe = safe.replace(escape(tok), chip.format(escape(tok)))
            linhas.append(
                f"<div style='margin-bottom:.5rem'><b>{escape(_CHAVE_LABEL.get(chave, chave))}:</b><br>"
                f"<span style='white-space:pre-wrap'>{safe}</span></div>"
            )
        return mark_safe("".join(linhas))


@admin.register(SessaoBot)
class SessaoBotAdmin(ModelAdmin):
    change_form_template = "admin/pedidos/sessaobot/change_form.html"
    list_display = ("telefone", "estado_badge", "atualizado_em")
    list_filter = ("estado_atual",)
    search_fields = ("telefone",)
    actions = ("reiniciar_conversa", "pausar_bot")
    # Tela somente leitura: o JSON cru não aparece (editar quebraria a conversa).
    readonly_fields = ("telefone", "estado_legivel", "atualizado_em", "historico", "resumo_carrinho", "acoes_conversa")
    fields = ("telefone", "estado_legivel", "atualizado_em", "acoes_conversa", "historico", "resumo_carrinho")

    def has_add_permission(self, request):
        # Conversas são criadas automaticamente pelo bot.
        return False

    def has_delete_permission(self, request, obj=None):
        return True

    @display(description=_("Estado da conversa"), ordering="estado_atual", label={
        "Menu principal": "info",
        "Aguardando pagamento": "warning",
        "No carrinho": "success",
    })
    def estado_badge(self, obj):
        return obj.get_estado_atual_display()

    @display(description=_("Estado da conversa"))
    def estado_legivel(self, obj):
        return obj.get_estado_atual_display()

    @display(description=_("Resumo do pedido em andamento"))
    def resumo_carrinho(self, obj):
        carrinho = obj.carrinho_json or {}
        endereco = carrinho.get("endereco") or {}
        itens = carrinho.get("itens") or []
        partes = []
        bairro = endereco.get("bairro")
        rua = endereco.get("rua") or endereco.get("endereco")
        if bairro or rua:
            local = ", ".join(p for p in (rua, bairro) if p)
            partes.append(f"<div><b>Endereço:</b> {escape(local)}</div>")
        if itens:
            linhas = "".join(
                f"<li>{escape(str(it.get('nome') or it.get('produto') or 'Item'))}"
                + (f" — {escape(str(it.get('peso_g')))}g" if it.get("peso_g") else "")
                + "</li>"
                for it in itens
            )
            partes.append(f"<div><b>Itens no carrinho ({len(itens)}):</b><ul>{linhas}</ul></div>")
        if not partes:
            return mark_safe("<span style='color:#9ca3af'>Nenhum item em andamento. "
                             "Conversa vazia ou recém-iniciada.</span>")
        return mark_safe("".join(partes))

    @display(description=_("Ações"))
    def acoes_conversa(self, obj):
        return format_html(
            '<a class="button" style="background:#d97706;color:#fff;border-radius:8px;padding:.4rem .9rem;'
            'text-decoration:none;" href="/pedidos/sessao/{}/reiniciar/">🔄 Reiniciar conversa</a>'
            '<a class="button" style="background:#dc2626;color:#fff;border-radius:8px;padding:.4rem .9rem;'
            'text-decoration:none;margin-left:5px;" href="/pedidos/sessao/{}/pausar/">⏸️ Pausar Bot</a>'
            '<span style="color:#6b7280;font-size:.8rem;margin-left:.5rem;display:block;margin-top:5px;">'
            'Reiniciar limpa o carrinho. Pausar desativa o bot (handoff para humano).</span>',
            obj.telefone, obj.telefone
        )

    @display(description=_("Conversa (cliente x bot)"))
    def historico(self, obj):
        logs = list(LogMensagem.objects.filter(telefone=obj.telefone).order_by("-criado_em")[:40])
        if not logs:
            return mark_safe("<span style='color:#9ca3af'>Sem mensagens registradas ainda.</span>")
        logs.reverse()  # mais antigas primeiro
        bolhas = []
        for log in logs:
            cliente = log.direcao == LogMensagem.Direcao.ENTRADA
            cor = "#dcf8c6" if cliente else "#ffffff"
            lado = "right" if cliente else "left"
            quem = "Cliente" if cliente else "Bot"
            quando = log.criado_em.strftime("%d/%m %H:%M")
            bolhas.append(
                f"<div style='display:flex;justify-content:flex-{'end' if cliente else 'start'};margin:.2rem 0'>"
                f"<div style='max-width:75%;background:{cor};color:#111;border:1px solid #e5e7eb;"
                f"border-radius:10px;padding:.4rem .6rem;font-size:.85rem;white-space:pre-wrap'>"
                f"<div style='font-size:.7rem;color:#6b7280;margin-bottom:.1rem'>{quem} · {quando}</div>"
                f"{escape(log.texto)}</div></div>"
            )
        return mark_safe(
            "<div style='background:#ece5dd;border-radius:10px;padding:.6rem;max-height:420px;"
            "overflow-y:auto'>" + "".join(bolhas) + "</div>"
        )

    @admin.action(description=_("Reiniciar conversa (limpa o carrinho)"))
    def reiniciar_conversa(self, request, queryset):
        n = 0
        for sessao in queryset:
            sessao.estado_atual = SessaoBot.Estado.MENU_PRINCIPAL
            sessao.carrinho_json = {}
            sessao.save(update_fields=["estado_atual", "carrinho_json"])
            n += 1
        self.message_user(request, f"{n} conversa(s) reiniciada(s). O cliente verá a saudação no próximo contato.")

    @admin.action(description=_("Pausar Bot (Handoff humano)"))
    def pausar_bot(self, request, queryset):
        n = 0
        for sessao in queryset:
            sessao.estado_atual = SessaoBot.Estado.ATENDIMENTO_HUMANO
            sessao.save(update_fields=["estado_atual"])
            n += 1
        self.message_user(request, f"{n} conversa(s) pausada(s). O bot irá ignorar as mensagens desses clientes.")


# ===================== Pedidos =====================
class ItemAcompanhamentoInline(TabularInline):
    model = ItemAcompanhamento
    extra = 0
    autocomplete_fields = ("produto",)


class ItemPedidoInline(TabularInline):
    model = ItemPedido
    extra = 0
    can_delete = False
    fields = ("modo", "produto", "peso_g", "variacao", "quantidade", "preco_unitario", "acompanhamentos_str", "observacoes", "subtotal_display")
    readonly_fields = fields
    tab = True

    def has_add_permission(self, request, obj=None):
        return False

    @display(description=_("Acompanhamentos"))
    def acompanhamentos_str(self, obj):
        if not obj.pk:
            return "—"
        itens = obj.acompanhamentos.all()
        return ", ".join(a.produto.nome for a in itens) or "—"

    @display(description=_("Subtotal"))
    def subtotal_display(self, obj):
        if not obj.pk:
            return "—"
        return _moeda(obj.subtotal)


@admin.register(Pedido)
class PedidoAdmin(ModelAdmin):
    list_display = ("id", "cliente", "status_badge", "valor_formatado", "tipo_entrega", "bairro", "agendada_badge", "impressa_badge", "criado_em")
    list_filter = ("status", "comanda_impressa", "data_agendada", "criado_em")
    list_filter_submit = True
    search_fields = ("cliente__telefone", "cliente__nome_whatsapp", "asaas_cobranca_id", "bairro")
    # O pedido vem pronto do WhatsApp: o lojista só muda o Status.
    readonly_fields = (
        "cliente", "valor_total", "data_agendada", "hora_agendada", "tipo_entrega", "endereco_entrega", "bairro", "cep", "taxa_entrega",
        "observacoes", "asaas_cobranca_id", "asaas_pix_copia_cola", "comanda_impressa",
        "impressa_em", "criado_em", "atualizado_em",
    )
    inlines = [ItemPedidoInline]
    list_per_page = 30
    change_list_template = "admin/pedidos/pedido_change_list.html"
    actions = ("concluir_pedido", "confirmar_pagamento", "reimprimir_comanda")

    def has_add_permission(self, request):
        # Pedidos entram somente pelo WhatsApp (bot). Nada de cadastro manual.
        return False

    @admin.action(description=_("✔️ Concluir pedido (entregue/pago)"))
    def concluir_pedido(self, request, queryset):
        # Fecha o pedido quando entrega/recebe o Pix. Avisa o cliente no WhatsApp.
        from bot.whatsapp import enviar_texto_sync
        from .models import mensagem

        abertos = queryset.exclude(status__in=[Pedido.Status.CONCLUIDO, Pedido.Status.CANCELADO])
        n = 0
        for pedido in abertos:
            pedido.status = Pedido.Status.CONCLUIDO
            pedido.save(update_fields=["status", "atualizado_em"])
            try:
                enviar_texto_sync(pedido.cliente.telefone, mensagem("PAGAMENTO_CONFIRMADO", pedido.cliente))
            except Exception:
                pass
            n += 1
        self.message_user(request, f"{n} pedido(s) concluído(s) e cliente avisado.")

    @admin.action(description=_("💳 Confirmar pagamento → preparar (modo pós-pagamento)"))
    def confirmar_pagamento(self, request, queryset):
        # Usado quando "Imprimir ao fechar" está DESLIGADO: o pedido só vai para a
        # cozinha (PREPARANDO = imprime) depois que o pagamento é confirmado aqui.
        from bot.whatsapp import enviar_texto_sync
        from .models import mensagem

        pendentes = queryset.filter(status=Pedido.Status.AGUARDANDO_PAGAMENTO)
        n = 0
        for pedido in pendentes:
            pedido.status = Pedido.Status.PREPARANDO
            pedido.comanda_impressa = False
            pedido.save(update_fields=["status", "comanda_impressa", "atualizado_em"])
            try:
                enviar_texto_sync(
                    pedido.cliente.telefone,
                    mensagem("PAGAMENTO_CONFIRMADO", pedido.cliente),
                )
            except Exception:  # não falha a confirmação por erro de envio
                pass
            n += 1
        ignorados = queryset.count() - n
        msg = f"{n} pagamento(s) confirmado(s) — comanda na fila e cliente avisado."
        if ignorados:
            msg += f" ({ignorados} já não estava(m) aguardando pagamento.)"
        self.message_user(request, msg)

    @admin.action(description=_("Reimprimir comanda (enviar para a impressora)"))
    def reimprimir_comanda(self, request, queryset):
        # Volta para a fila de impressão: o agente no PC do restaurante imprime em segundos.
        n = queryset.update(
            status=Pedido.Status.PREPARANDO, comanda_impressa=False, impressa_em=None
        )
        self.message_user(
            request,
            f"{n} pedido(s) na fila de impressão. Se o agente estiver rodando, imprime em instantes.",
        )
    fieldsets = (
        (None, {"fields": ("cliente", "status", "valor_total", "tipo_entrega", "data_agendada", "hora_agendada")}),
        (_("Endereço e Taxa"), {"fields": ("endereco_entrega", "bairro", "cep", "taxa_entrega", "observacoes")}),
        (_("Pagamento (Asaas)"), {"fields": ("asaas_cobranca_id", "asaas_pix_copia_cola")}),
        (_("Cozinha"), {"fields": ("comanda_impressa", "impressa_em")}),
        (_("Datas"), {"fields": ("criado_em", "atualizado_em"), "classes": ("collapse",)}),
    )

    @display(description=_("Status"), ordering="status", label={
        "Aguardando pagamento": "warning",
        "Preparando": "info",
        "Saiu para Entrega": "primary",
        "Concluído": "success",
        "Cancelado": "danger",
    })
    def status_badge(self, obj):
        return obj.get_status_display()

    @display(description=_("Total"), ordering="valor_total")
    def valor_formatado(self, obj):
        return _moeda(obj.valor_total)

    @display(description=_("Comanda"), label={"Impressa": "success", "Pendente": "warning"})
    def impressa_badge(self, obj):
        return "Impressa" if obj.comanda_impressa else "Pendente"

    @display(description=_("Agendado para"), ordering="data_agendada", label={
        True: "warning",
    })
    def agendada_badge(self, obj):
        if obj.data_agendada:
            hora_str = f" às {obj.hora_agendada.strftime('%H:%M')}" if obj.hora_agendada else ""
            return f"{obj.data_agendada.strftime('%d/%m/%Y')}{hora_str}"
        return "Hoje"


@admin.register(PerfilFluxo)
class PerfilFluxoAdmin(ModelAdmin):
    change_list_template = "admin/pedidos/perfilfluxo/change_list.html"
    list_display = ("nome", "status_meta_api", "qtd_mensagens", "acoes")
    search_fields = ("nome",)

    @display(description=_("Status WhatsApp (Meta API)"))
    def status_meta_api(self, obj):
        if obj.ativo:
            return format_html(
                '<div style="display:flex;gap:8px;align-items:center;">'
                '<span style="background:#16a34a;color:#fff;padding:4px 10px;border-radius:12px;font-weight:bold;font-size:0.78rem;">'
                '★ ATIVO NO WHATSAPP</span>'
                '<a class="button" style="background:#dc2626;color:#fff;border-radius:12px;padding:3px 10px;text-decoration:none;font-size:0.78rem;" '
                'href="/pedidos/fluxo/{}/desativar/">❌ Desconectar</a>'
                '</div>',
                obj.id,
            )
        return format_html(
            '<a class="button" style="background:#4b5563;color:#fff;border-radius:12px;padding:3px 10px;text-decoration:none;font-size:0.78rem;" '
            'href="/pedidos/fluxo/{}/ativar/">⚡ Usar na Meta API</a>',
            obj.id,
        )

    @display(description=_("Mensagens"))
    def qtd_mensagens(self, obj):
        return obj.mensagens.count()

    @display(description=_("Ações"))
    def acoes(self, obj):
        return format_html(
            '<a class="button" style="background:#d97706;color:#fff;border-radius:6px;padding:.25rem .65rem;text-decoration:none;" '
            'href="/pedidos/fluxo/{}/editar/">✏️ Editar Fluxo</a> '
            '<a class="button" style="background:#2563eb;color:#fff;border-radius:6px;padding:.25rem .65rem;text-decoration:none;" '
            'href="/simulador/?perfil={}">🧪 Testar no Simulador</a>',
            obj.id, obj.id,
        )


def _moeda_br(v):
    if v is None:
        return ""
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


@admin.register(EncomendaNatal)
class EncomendaNatalAdmin(LocalizedAdminMixin, ModelAdmin):
    """O caderno da Ceia de Natal: quem pediu, o quê, para quando e quanto falta pagar."""

    list_display = ("ficha", "whatsapp", "entrega", "resumo_pedido", "status", "pagamento", "veio_de")
    actions = ["sinal_pago_na_loja", "imprimir_comanda"]
    list_display_links = None
    list_editable = ("status",)
    list_filter = ("status", "origem", "recebe", "data_entrega")
    search_fields = ("nome", "telefone", "pedido", "endereco", "observacoes")
    change_list_template = "admin/pedidos/encomendanatal/change_list.html"
    readonly_fields = ("origem", "criado_em", "atualizado_em", "impressa_em")
    fieldsets = (
        (_("Cliente"), {"fields": ("nome", "telefone", "recebe", "endereco")}),
        (_("Pedido"), {"fields": ("pedido", ("data_entrega", "horario"))}),
        (_("Pagamento"), {
            "fields": (("sinal_valor", "forma_sinal", "sinal_pago_em"), ("valor_total", "valor_pago")),
            "description": _("O sinal pago no Pix pelo WhatsApp é marcado sozinho. O valor total "
                             "só se sabe depois de pesar os itens prontos."),
        }),
        (_("Acompanhamento"), {"fields": ("status", "observacoes", ("origem", "criado_em", "atualizado_em"),
                                          ("na_fila_impressao", "impressa_em"))}),
    )

    def save_model(self, request, obj, form, change):
        if not change:
            obj.origem = EncomendaNatal.Origem.PAINEL
        super().save_model(request, obj, form, change)

    def _dados(self, obj) -> dict:
        """Tudo o que o modal mostra, já formatado."""
        from bot.views import _fone_bonito

        entrega = obj.data_entrega.strftime("%d/%m/%Y") if obj.data_entrega else "a combinar"
        if obj.horario:
            entrega += f" · {obj.horario}"
        return {
            "nome": obj.nome, "fone": _fone_bonito(obj.telefone), "tel": obj.telefone,
            "wa": obj.link_whatsapp, "conversa": f"/atendimento/?tel={obj.telefone}",
            "editar": f"/admin/pedidos/encomendanatal/{obj.pk}/change/",
            "status": obj.get_status_display(), "status_cod": obj.status,
            "recebe": obj.get_recebe_display(), "endereco": obj.endereco,
            "pedido": obj.pedido, "observacoes": obj.observacoes, "entrega": entrega,
            "total": _moeda_br(obj.valor_total), "pago": _moeda_br(obj.valor_pago),
            "falta": _moeda_br(obj.falta_pagar),
            "sinal": self._sinal_txt(obj),
            "origem": obj.get_origem_display(),
            "criado": timezone.localtime(obj.criado_em).strftime("%d/%m/%Y %H:%M"),
        }

    @admin.display(description="Cliente", ordering="nome")
    def ficha(self, obj):
        return format_html(
            '<button type="button" class="font-semibold text-primary-600 hover:underline text-left" '
            'data-ficha="{}" onclick="natalAbrir(this)">{}</button>',
            json.dumps(self._dados(obj)), obj.nome)

    @admin.display(description="WhatsApp", ordering="telefone")
    def whatsapp(self, obj):
        from bot.views import _fone_bonito
        return format_html('<a href="{}" target="_blank" rel="noopener" '
                           'class="text-green-700 font-semibold">🟢 {}</a>',
                           obj.link_whatsapp, _fone_bonito(obj.telefone))

    @admin.display(description="Entrega", ordering="data_entrega")
    def entrega(self, obj):
        if not obj.data_entrega:
            return "a combinar"
        return obj.data_entrega.strftime("%d/%m") + (f" · {obj.horario}" if obj.horario else "")

    @admin.display(description="Pedido")
    def resumo_pedido(self, obj):
        texto = " ".join((obj.pedido or "").split())
        return (texto[:60] + "…") if len(texto) > 60 else (texto or "—")

    @staticmethod
    def _sinal_txt(obj) -> str:
        valor = _moeda_br(obj.sinal_valor)
        if obj.sinal_pago_em:
            quando = timezone.localtime(obj.sinal_pago_em).strftime("%d/%m")
            onde = "no Pix" if obj.forma_sinal == "PIX" else "na loja"
            return f"✅ Sinal de {valor} pago {onde} em {quando}"
        if obj.forma_sinal == "PIX":
            return f"⏳ Sinal de {valor} — Pix enviado, aguardando pagamento"
        if obj.forma_sinal == "LOJA":
            return f"⏳ Sinal de {valor} — vai pagar na loja"
        return f"Sinal de {valor} ainda não combinado"

    @admin.action(description="🖨️ Imprimir comanda")
    def imprimir_comanda(self, request, queryset):
        n = queryset.update(na_fila_impressao=True)
        self.message_user(request, f"{n} comanda(s) na fila da impressora. Saem assim que o "
                                   "programa da impressora estiver ligado no PC da loja.")

    @admin.action(description="✅ Sinal pago na loja")
    def sinal_pago_na_loja(self, request, queryset):
        n = 0
        for enc in queryset.filter(sinal_pago_em__isnull=True):
            enc.sinal_pago_em = timezone.now()
            enc.forma_sinal = "LOJA"
            enc.valor_pago = (enc.valor_pago or 0) + enc.sinal_valor
            if enc.status in (EncomendaNatal.Status.NOVO, EncomendaNatal.Status.AGUARDANDO_SINAL):
                enc.status = EncomendaNatal.Status.RESERVADO
            enc.save()
            n += 1
        self.message_user(request, f"{n} encomenda(s) marcada(s) como reservada(s) com sinal pago na loja.")

    @admin.display(description="Pagamento")
    def pagamento(self, obj):
        if obj.valor_total is None:
            if obj.sinal_pago_em:
                return format_html('<span class="text-green-700 font-semibold">✅ Sinal {}</span>',
                                   _moeda_br(obj.sinal_valor))
            return "⏳ Sinal no Pix" if obj.forma_sinal == "PIX" else (
                "⏳ Sinal na loja" if obj.forma_sinal == "LOJA" else "—")
        falta = obj.falta_pagar
        if not falta:
            return format_html('<span class="text-green-700 font-semibold">✅ Pago {}</span>',
                               _moeda_br(obj.valor_total))
        return f"Falta {_moeda_br(falta)} de {_moeda_br(obj.valor_total)}"

    @admin.display(description="Veio de", ordering="origem")
    def veio_de(self, obj):
        return "🤖 Bot" if obj.origem == EncomendaNatal.Origem.BOT else "✍️ Painel"

    def changelist_view(self, request, extra_context=None):
        ativas = EncomendaNatal.objects.exclude(status=EncomendaNatal.Status.CANCELADO)
        soma = ativas.aggregate(total=Sum("valor_total"), pago=Sum("valor_pago"))
        extra_context = {**(extra_context or {}), "natal_resumo": {
            "total": ativas.count(),
            "novas": ativas.filter(status=EncomendaNatal.Status.NOVO).count(),
            "sinal": ativas.filter(status=EncomendaNatal.Status.AGUARDANDO_SINAL).count(),
            "reservadas": ativas.filter(status=EncomendaNatal.Status.RESERVADO).count(),
            "valor": _moeda_br(soma["total"] or 0),
            "pago": _moeda_br(soma["pago"] or 0),
        }}
        return super().changelist_view(request, extra_context)
