from decimal import ROUND_HALF_UP, Decimal

import re
import secrets

from django.db import models
from django.utils import timezone

CENTAVO = Decimal("0.01")


class ConfiguracaoLoja(models.Model):
    """Configurações gerais da loja (registro único / singleton).

    Centraliza valores que não devem ficar 'chumbados' no código: preços por
    quilo, mensagens do bot, taxa de entrega, horário de funcionamento e Pix.
    """

    nome_loja = models.CharField("Nome da loja", max_length=120, default="Big Kilo")
    slogan = models.CharField("Slogan", max_length=160, default="Comida Caseira")

    # Mensagens do bot
    mensagem_abertura = models.TextField(
        "Mensagem de boas-vindas",
        default=(
            "Olá! Que bom que você entrou em contato com o Big Kilo 🍽️\n"
            "Atendemos a região do Novo Leblon e arredores."
        ),
        help_text="ℹ️ Primeira mensagem que o cliente recebe ao chamar no WhatsApp.",
    )
    area_atendimento_texto = models.CharField(
        "Área de atendimento (resumo)", max_length=200,
        default="Novo Leblon e arredores (Barra da Tijuca)",
        help_text="ℹ️ Frase curta sobre onde vocês entregam. Aparece logo no início da conversa.",
    )

    # Preços da REFEIÇÃO COMPLETA por faixa de peso (acompanhamentos + proteína)
    completa_300 = models.DecimalField("Completa 300g", max_digits=8, decimal_places=2, default=Decimal("31.97"))
    completa_500 = models.DecimalField("Completa 500g", max_digits=8, decimal_places=2, default=Decimal("50.95"))
    completa_700 = models.DecimalField("Completa 700g", max_digits=8, decimal_places=2, default=Decimal("69.93"))
    completa_1000 = models.DecimalField("Completa 1kg", max_digits=8, decimal_places=2, default=Decimal("90.00"))
    # Limites de acompanhamentos / proteínas por faixa
    lim_acomp_300 = models.PositiveSmallIntegerField("Máx. acomp. 300g", default=2)
    lim_acomp_500 = models.PositiveSmallIntegerField("Máx. acomp. 500g", default=3)
    lim_acomp_700 = models.PositiveSmallIntegerField("Máx. acomp. 700g", default=4)
    lim_acomp_1000 = models.PositiveSmallIntegerField("Máx. acomp. 1kg", default=5)
    lim_prot_300 = models.PositiveSmallIntegerField("Máx. proteína 300g", default=1)
    lim_prot_500 = models.PositiveSmallIntegerField("Máx. proteína 500g", default=1)
    lim_prot_700 = models.PositiveSmallIntegerField("Máx. proteína 700g", default=2)
    lim_prot_1000 = models.PositiveSmallIntegerField("Máx. proteína 1kg", default=3)

    # Preços de SÓ PROTEÍNA por faixa de peso
    proteina_300 = models.DecimalField("Só proteína 300g", max_digits=8, decimal_places=2, default=Decimal("42.47"))
    proteina_500 = models.DecimalField("Só proteína 500g", max_digits=8, decimal_places=2, default=Decimal("68.45"))
    proteina_700 = models.DecimalField("Só proteína 700g", max_digits=8, decimal_places=2, default=Decimal("94.43"))
    proteina_1000 = models.DecimalField("Só proteína 1kg", max_digits=8, decimal_places=2, default=Decimal("133.40"))

    # Preços de SÓ GUARNIÇÃO por faixa de peso
    guarnicao_500 = models.DecimalField("Só guarnição 500g", max_digits=8, decimal_places=2, default=Decimal("46.90"))
    guarnicao_700 = models.DecimalField("Só guarnição 700g", max_digits=8, decimal_places=2, default=Decimal("40.00"))
    guarnicao_1000 = models.DecimalField("Só guarnição 1kg", max_digits=8, decimal_places=2, default=Decimal("60.00"))

    # Entrega e pagamento
    taxa_entrega = models.DecimalField(
        "Taxa de entrega", max_digits=8, decimal_places=2, default=Decimal("7.00"),
        help_text="Uma por pedido. Entra no Pix do cliente; o restaurante repassa ao entregador.",
    )
    chave_pix = models.CharField(
        "Chave Pix", max_length=140, blank=True,
        help_text="ℹ️ Sua chave Pix REAL. É ela que gera o 'copia e cola' com o valor do pedido para o cliente pagar.",
    )
    email_encomendas = models.EmailField(
        "E-mail para avisos de encomenda", blank=True, default="ltratch@yahoo.com.br",
        help_text="ℹ️ Recebe um aviso sempre que alguém pedir encomenda pelo bot, "
                  "com link para responder o cliente no WhatsApp.",
    )
    # Os dois canais fecham separado: pode faltar entregador para a rua e o shopping
    # continuar sendo atendido a pé, ou o contrário.
    bot_pausado = models.BooleanField(
        "Fechar delivery para clientes", default=False,
        help_text="ℹ️ Clientes que mandarem mensagem recebem só o aviso abaixo, "
                  "sem conseguir pedir. Os lojistas continuam sendo atendidos.",
    )
    pausado_lojista = models.BooleanField(
        "Fechar delivery para lojistas", default=False,
        help_text="ℹ️ Lojistas dos shoppings recebem só o aviso abaixo. "
                  "Os clientes continuam sendo atendidos.",
    )
    # Fechar vale só pelo dia. Quem fecha às 15h não volta à meia-noite para reabrir,
    # e o delivery amanhecia fechado sem ninguém perceber — o prejuízo é invisível.
    pausado_cliente_em = models.DateField("Clientes fechados em", null=True, blank=True, editable=False)
    pausado_lojista_em = models.DateField("Lojistas fechados em", null=True, blank=True, editable=False)
    mensagem_pausa = models.TextField(
        "Aviso enquanto pausado",
        default=(
            "Olá! 🍽️\n"
            "No momento não estamos aceitando pedidos pelo WhatsApp.\n\n"
            "Volte mais tarde ou peça por outro canal. Até já! 😊"
        ),
        help_text="ℹ️ Mensagem enviada a quem chamar enquanto o bot estiver pausado.",
    )
    # A quentinha do lojista era descrita e composta no código. Vindo do banco, o
    # restaurante gira as saladas e o texto sem precisar de deploy — e salada que
    # acabou some sozinha, porque são os mesmos produtos do cardápio.
    quentinha_inclui = models.CharField(
        "A quentinha vem com", max_length=120, default="arroz, feijão, farofa e salada",
        help_text="ℹ️ O que acompanha a proteína. Aparece na tela do lojista.",
    )
    # Depois deste horário não há entregador para os shoppings: o lojista continua
    # pedindo pelo bot, mas busca no restaurante (e sem taxa de entrega).
    lojista_entrega_ate = models.TimeField(
        "Entrega nos shoppings até", null=True, blank=True, default="17:00",
        help_text="ℹ️ Depois deste horário o pedido do lojista vira retirada na loja, sem taxa "
                  "de entrega. Deixe vazio para entregar até a loja fechar.",
    )
    quentinha_saladas = models.ManyToManyField(
        "cardapio.Produto", blank=True, related_name="quentinhas_salada",
        verbose_name="Saladas da quentinha",
        help_text="ℹ️ As saladas que o lojista escolhe. Use os acompanhamentos que já "
                  "existem no cardápio: assim, salada marcada como esgotada some daqui também.",
    )
    oferecer_ifood = models.BooleanField(
        "Oferecer o iFood quando fechado", default=True,
        help_text="ℹ️ Desmarque quando o restaurante estiver fechado de verdade (feriado, "
                  "folga): aí não há quem cozinhe, e mandar o cliente ao iFood é mandá-lo "
                  "a uma porta fechada. Deixe marcado quando só o delivery parou — falta "
                  "de entregador, por exemplo — e a cozinha segue trabalhando.",
    )
    # "Falar com a loja" no bot abre este WhatsApp com o pedido já escrito. Responder
    # pelo número do bot dependia de alguém olhar o painel — e ninguém via a tempo.
    whatsapp_atendimento = models.CharField(
        "WhatsApp de atendimento", max_length=20, default="5521993032175",
        help_text="ℹ️ Número que o cliente chama ao tocar \"Falar com a loja\" no bot. Com DDI e "
                  "DDD, só números. Ex.: 5521993032175",
    )
    # Ceia de Natal no menu do bot. Some sozinha depois do prazo: ninguém precisa
    # lembrar de desligar no dia 23.
    ceia_natal_ativa = models.BooleanField(
        "Mostrar Natal e Ano Novo no bot", default=True,
        help_text="ℹ️ Aparece no menu do cliente como \"🎄 Ceia de Natal\". Quem toca recebe a "
                  "foto, deixa nome e endereço, e o pedido cai em Encomendas de Natal.",
    )
    ceia_natal_ate = models.DateField(
        "Encomendas da Ceia até", null=True, blank=True,
        help_text="ℹ️ Último dia em que a opção aparece. Depois disso ela some sozinha.",
    )
    foto_ceia = models.ForeignKey(
        "cardapio.FotoCardapio", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", verbose_name="Foto da Ceia",
        help_text="ℹ️ A arte enviada a quem escolhe a Ceia de Natal.",
    )
    ceia_datas_retirada = models.CharField(
        "Datas de retirada", max_length=200, default="23/12, 24/12, 30/12, 31/12",
        help_text="ℹ️ As datas que o cliente vê para retirar a encomenda, separadas por vírgula. "
                  "Ele também pode digitar outra data.",
    )
    ceia_horarios = models.CharField(
        "Horários de retirada", max_length=120, default="11h, 12h, 14h, 16h",
        help_text="ℹ️ Separados por vírgula.",
    )
    ceia_sinal = models.DecimalField(
        "Sinal da encomenda", max_digits=8, decimal_places=2, default=Decimal("50.00"),
        help_text="ℹ️ Valor pago por Pix no bot ou na loja para garantir cada encomenda.",
    )
    link_ifood = models.URLField(
        "Link do iFood", max_length=300, blank=True,
        help_text="ℹ️ Cole o link da loja no iFood. Com o delivery fechado, quem mandar "
                  "mensagem recebe este link para pedir por lá. Deixe vazio para só avisar "
                  "que está fechado.",
    )
    exigir_pagamento = models.BooleanField(
        "Exigir pagamento pelo bot", default=True,
        help_text="ℹ️ Desligue para o cliente fechar o pedido SEM Pix (a comanda imprime na hora e o "
                  "pagamento é combinado na loja). Útil para testar a impressão.",
    )
    token_cozinha = models.CharField(
        "Link do Modo Cozinha", max_length=40, blank=True, editable=False,
        help_text="Chave secreta do link que a cozinha salva na tela inicial do celular. "
                  "Apague este campo para gerar um novo e derrubar o antigo.",
    )
    imprimir_ao_fechar = models.BooleanField(
        "Imprimir ao fechar o pedido", default=True,
        help_text="ℹ️ Imprime a comanda assim que o cliente fecha o pedido (a cozinha já começa), sem esperar "
                  "a confirmação do pagamento. Desligue para imprimir só depois de confirmar o Pix no painel.",
    )

    # Horário de funcionamento
    hora_abertura = models.TimeField(
        "Abre às", default="11:00", help_text="ℹ️ Fora do horário o bot avisa que está fechado.",
    )
    hora_fechamento = models.TimeField("Fecha às", default="20:00")
    dias_funcionamento = models.JSONField(
        "Dias de funcionamento", default=list, blank=True,
        help_text="Lista de dias (0=Seg ... 6=Dom). Vazio = todos os dias.",
    )

    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        verbose_name = "Configuração da loja"
        verbose_name_plural = "Configuração da loja"

    def __str__(self):
        return self.nome_loja

    # ---- Fechamento com validade: fecha na mão, abre sozinho no dia seguinte ----
    PAUSAS = {"bot_pausado": "pausado_cliente_em", "pausado_lojista": "pausado_lojista_em"}

    def _pausa_de_hoje(self, campo_flag: str) -> bool:
        """True se o fechamento ainda vale. Fechamento de ontem já não vale."""
        if not getattr(self, campo_flag):
            return False
        quando = getattr(self, self.PAUSAS[campo_flag])
        if quando is None:
            return True            # fechado antes deste campo existir: vale até desligarem
        return quando >= timezone.localdate()

    @property
    def fechado_cliente(self) -> bool:
        return self._pausa_de_hoje("bot_pausado")

    @property
    def fechado_lojista(self) -> bool:
        return self._pausa_de_hoje("pausado_lojista")

    @property
    def entrega_lojista_encerrada(self) -> bool:
        """Já passou do horário de entrega nos shoppings (o lojista retira na loja)."""
        limite = self.lojista_entrega_ate
        if not limite:
            return False
        if isinstance(limite, str):        # default ainda não relido do banco
            from datetime import time as _t
            h, m = limite.split(":")[:2]
            limite = _t(int(h), int(m))
        return timezone.localtime().time() >= limite

    def limpar_pausa_vencida(self) -> bool:
        """Apaga a marca do fechamento de ontem, para o painel não mostrar fechado
        um delivery que já está atendendo. Devolve True se mexeu em algo."""
        hoje = timezone.localdate()
        campos = []
        for flag, data in self.PAUSAS.items():
            quando = getattr(self, data)
            if getattr(self, flag) and quando is not None and quando < hoje:
                setattr(self, flag, False)
                setattr(self, data, None)
                campos += [flag, data]
        if campos:
            self.save(update_fields=campos)
        return bool(campos)

    def save(self, *args, **kwargs):
        self.pk = 1  # garante registro único
        # Carimba o dia do fechamento venha de onde vier (painel, Modo Cozinha, script).
        extras = []
        for flag, data in self.PAUSAS.items():
            if getattr(self, flag) and getattr(self, data) is None:
                setattr(self, data, timezone.localdate())
                extras.append(data)
            elif not getattr(self, flag) and getattr(self, data) is not None:
                setattr(self, data, None)
                extras.append(data)
        campos = kwargs.get("update_fields")
        if campos is not None and extras:
            kwargs["update_fields"] = list(dict.fromkeys(list(campos) + extras))
        if not self.token_cozinha:
            # Nasce sozinho: se alguém apagar o campo, o link antigo morre e sai um novo.
            self.token_cozinha = secrets.token_urlsafe(24)
            campos = kwargs.get("update_fields")
            if campos is not None and "token_cozinha" not in campos:
                kwargs["update_fields"] = list(campos) + ["token_cozinha"]
        super().save(*args, **kwargs)

    def texto_pausa(self) -> str:
        """O aviso de delivery fechado, com o caminho do iFood quando houver.

        Fechar sem dar uma saída manda o cliente embora; com o link ele pede
        pelo iFood e a venda não se perde.
        """
        texto = (self.mensagem_pausa or "").strip()
        link = (self.link_ifood or "").strip()
        if not link or not self.oferecer_ifood:
            return texto
        convite = (
            "🛵 *Mas você pode pedir agora pelo iFood:*\n"
            f"{link}"
        )
        return f"{texto}\n\n{convite}" if texto else convite

    @property
    def link_cozinha(self) -> str:
        from django.conf import settings
        base = (getattr(settings, "BASE_URL", "") or "").rstrip("/")
        return f"{base}/cozinha/?k={self.token_cozinha}"

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def ceia_aberta(self) -> bool:
        """A opção da Ceia está no ar hoje? (ligada e dentro do prazo)."""
        if not self.ceia_natal_ativa:
            return False
        return self.ceia_natal_ate is None or timezone.localdate() <= self.ceia_natal_ate

    @property
    def encomenda_comum_oculta(self) -> bool:
        """"Encomenda outro dia" fora do menu na temporada de Natal e Ano Novo.

        Em 12/2026 clientes tocavam nela achando que era a encomenda da Ceia. O
        restaurante pediu para tirar até o Ano Novo: some enquanto a Ceia estiver
        ligada e volta sozinha em 02/01, sem ninguém precisar lembrar de religar.
        """
        from datetime import date as _date

        if not self.ceia_natal_ativa:
            return False
        ate = self.ceia_natal_ate
        if ate is None:
            return True
        ano = ate.year + 1 if ate.month >= 7 else ate.year
        return timezone.localdate() < _date(ano, 1, 2)

    @property
    def esta_aberta(self) -> bool:
        agora = timezone.localtime()
        if self.dias_funcionamento and agora.weekday() not in self.dias_funcionamento:
            return False
        return self.hora_abertura <= agora.time() <= self.hora_fechamento

    # ---- Tabela de preços por faixa de peso ----
    def preco_completa(self, peso_g: int) -> Decimal:
        return {300: self.completa_300, 500: self.completa_500, 700: self.completa_700, 1000: getattr(self, 'completa_1000', Decimal("90.00"))}[peso_g]

    def preco_proteina(self, peso_g: int) -> Decimal:
        return {
            300: self.proteina_300, 500: self.proteina_500,
            700: self.proteina_700, 1000: self.proteina_1000,
        }[peso_g]

    def preco_guarnicao(self, peso_g: int) -> Decimal:
        return {
            500: self.guarnicao_500, 700: self.guarnicao_700, 1000: self.guarnicao_1000,
        }[peso_g]

    def lim_acomp(self, peso_g: int) -> int:
        return {300: self.lim_acomp_300, 500: self.lim_acomp_500, 700: self.lim_acomp_700, 1000: self.lim_acomp_1000}[peso_g]

    def lim_prot(self, peso_g: int) -> int:
        return {300: self.lim_prot_300, 500: self.lim_prot_500, 700: self.lim_prot_700, 1000: self.lim_prot_1000}[peso_g]


class AreaEntrega(models.Model):
    """Bairro / faixa de CEP atendido. Usado para validar o raio de entrega."""

    bairro = models.CharField(
        "Bairro", max_length=120,
        help_text="ℹ️ Bairro atendido. O bot só aceita pedidos dos bairros cadastrados aqui.",
    )
    cep_inicio = models.CharField(
        "CEP inicial", max_length=9, blank=True,
        help_text="ℹ️ Opcional. Início da faixa de CEP atendida. Ex.: 22790-000.",
    )
    cep_fim = models.CharField(
        "CEP final", max_length=9, blank=True, help_text="ℹ️ Opcional. Fim da faixa. Ex.: 22799-999.",
    )
    ativo = models.BooleanField("Ativo", default=True, help_text="ℹ️ Desmarque para parar de atender este bairro.")

    class Meta:
        verbose_name = "Área de entrega"
        verbose_name_plural = "Áreas de entrega"
        ordering = ["bairro"]

    def __str__(self):
        return self.bairro

    @staticmethod
    def _cep_num(cep: str) -> int | None:
        digitos = "".join(c for c in (cep or "") if c.isdigit())
        return int(digitos) if digitos else None

    def cobre_cep(self, cep: str) -> bool:
        ini, alvo = self._cep_num(self.cep_inicio), self._cep_num(cep)
        fim = self._cep_num(self.cep_fim) or ini  # Se não preencheu o fim, considera igual ao início
        
        if not (ini and fim and alvo):
            return False
        return ini <= alvo <= fim

    @classmethod
    def atende(cls, bairro: str = "", cep: str = "") -> bool:
        """True se o endereço (bairro ou CEP) está em alguma área ativa."""
        if cep and cls.por_cep(cep):
            return True
        bairro_norm = (bairro or "").strip().lower()
        if bairro_norm:
            return cls.objects.filter(ativo=True, bairro__iexact=bairro_norm).exists()
        return False

    @classmethod
    def por_cep(cls, cep: str):
        """Retorna a primeira área ativa que cobre o CEP, ou None."""
        for area in cls.objects.filter(ativo=True):
            if area.cobre_cep(cep):
                return area
        return None


class Cliente(models.Model):
    telefone = models.CharField(
        "Telefone (WhatsApp)", max_length=20, unique=True,
        help_text="Identificador único no WhatsApp (E.164, ex.: 5521999998888).",
    )
    nome_whatsapp = models.CharField("Nome no WhatsApp", max_length=120, blank=True)
    asaas_cliente_id = models.CharField(
        "ID do cliente (Asaas)", max_length=60, blank=True, db_index=True,
        help_text="Reutilizado para não recriar o cliente a cada cobrança.",
    )
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)

    class Meta:
        verbose_name = "Cliente"
        verbose_name_plural = "Clientes"
        ordering = ["-criado_em"]

    def __str__(self):
        return f"{self.nome_whatsapp or 'Cliente'} - {self.telefone}"


class SessaoBot(models.Model):
    class Estado(models.TextChoices):
        ATENDIMENTO_HUMANO = "ATENDIMENTO_HUMANO", "Atendimento Humano (Pausado)"
        MENU_PRINCIPAL = "MENU_PRINCIPAL", "Menu principal"
        PEDINDO_ENDERECO = "PEDINDO_ENDERECO", "Pedindo endereço (bairro)"
        PEDINDO_RUA = "PEDINDO_RUA", "Pedindo endereço (rua)"
        PEDINDO_CEP = "PEDINDO_CEP", "Pedindo CEP"
        ESCOLHENDO_PESO = "ESCOLHENDO_PESO", "Escolhendo peso"
        ESCOLHENDO_ITENS = "ESCOLHENDO_ITENS", "Escolhendo proteína"
        ESCOLHENDO_TIPO_GRANDE_PORCAO = "ESCOLHENDO_TIPO_GRANDE_PORCAO", "Escolhendo tipo G.P."
        MONTANDO_PRATO = "MONTANDO_PRATO", "Montando prato"
        ESCOLHENDO_FIXO = "ESCOLHENDO_FIXO", "Escolhendo item"
        ESCOLHENDO_FAIXA = "ESCOLHENDO_FAIXA", "Escolhendo tamanho"
        NO_CARRINHO = "NO_CARRINHO", "No carrinho"
        FINALIZANDO = "FINALIZANDO", "Finalizando"
        AGUARDANDO_PAGAMENTO = "AGUARDANDO_PAGAMENTO", "Aguardando pagamento"
        CONFIRMANDO_ITEM = "CONFIRMANDO_ITEM", "Confirmando item montado"
        OFERTA_BEBIDA = "OFERTA_BEBIDA", "Escolhendo bebida/sobremesa extra"
        PERGUNTANDO_MAIS_ITEM = "PERGUNTANDO_MAIS_ITEM", "Pedir mais itens? (legado)"
        RESUMO_CARRINHO = "RESUMO_CARRINHO", "Resumo do carrinho"
        CORRIGINDO_PEDIDO = "CORRIGINDO_PEDIDO", "Corrigindo o pedido"
        ESCOLHENDO_PAGAMENTO = "ESCOLHENDO_PAGAMENTO", "Escolhendo forma de pagamento"
        PERGUNTANDO_ADICIONAR = "PERGUNTANDO_ADICIONAR", "O que adicionar?"
        PEDINDO_ENDERECO_COMPLETO = "PEDINDO_ENDERECO_COMPLETO", "Pedindo endereço completo"
        ENCOMENDA_FUTURA = "ENCOMENDA_FUTURA", "Encomenda futura (Data)"
        ENCOMENDA_HORARIO = "ENCOMENDA_HORARIO", "Encomenda futura (Horário)"
        TIPO_ENTREGA_INICIAL = "TIPO_ENTREGA_INICIAL", "Escolhendo Entrega/Retirada Inicial"
        ESCOLHENDO_PUBLICO = "ESCOLHENDO_PUBLICO", "Cliente ou lojista?"
        ESCOLHENDO_PONTO = "ESCOLHENDO_PONTO", "Lojista: em qual shopping?"
        PEDINDO_LOJA = "PEDINDO_LOJA", "Lojista: qual loja?"
        LOJISTA_MENU = "LOJISTA_MENU", "Lojista: menu"
        LOJISTA_PROTEINA = "LOJISTA_PROTEINA", "Lojista: escolhendo proteína"
        LOJISTA_SALADA = "LOJISTA_SALADA", "Lojista: escolhendo salada"
        SANDUICHE_SALADA = "SANDUICHE_SALADA", "Sanduíche: com salada?"
        CEIA_NOME = "CEIA_NOME", "Ceia de Natal: nome"
        CEIA_ENDERECO = "CEIA_ENDERECO", "Ceia de Natal: endereço"
        CEIA = "CEIA", "Encomenda de Natal e Ano Novo"
        ESCOLHENDO_TIPO_ENTREGA = "ESCOLHENDO_TIPO_ENTREGA", "Escolhendo Entrega/Retirada"

    telefone = models.CharField("Telefone", max_length=20, primary_key=True)
    estado_atual = models.CharField(
        "Estado atual", max_length=30, choices=Estado.choices, default=Estado.MENU_PRINCIPAL
    )
    carrinho_json = models.JSONField("Carrinho (JSON)", default=dict, blank=True)
    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        verbose_name = "Conversa (WhatsApp)"
        verbose_name_plural = "Conversas (WhatsApp)"

    def __str__(self):
        return f"{self.telefone} [{self.get_estado_atual_display()}]"


class Encomenda(models.Model):
    """Pedido de encomenda feito pelo bot, aguardando contato humano.

    A encomenda não é fechada pelo bot (itens, data e pagamento são combinados a
    dois), então ela não vira Pedido. Sem este registro, o interesse do cliente
    não aparecia em lugar nenhum do painel.
    """

    class Status(models.TextChoices):
        AGUARDANDO = "AGUARDANDO", "Aguardando contato"
        EM_CONTATO = "EM_CONTATO", "Em negociação"
        FECHADA = "FECHADA", "Fechada"
        PERDIDA = "PERDIDA", "Perdida"

    cliente = models.ForeignKey(
        "pedidos.Cliente", on_delete=models.PROTECT, related_name="encomendas",
        verbose_name="Cliente",
    )
    status = models.CharField(
        "Situação", max_length=12, choices=Status.choices, default=Status.AGUARDANDO, db_index=True,
    )
    observacoes = models.TextField(
        "Observações", blank=True,
        help_text="ℹ️ O que o cliente pediu, data combinada, valores — anote aqui.",
    )
    criado_em = models.DateTimeField("Pedida em", auto_now_add=True, db_index=True)
    atendido_em = models.DateTimeField("Atendida em", null=True, blank=True)

    class Meta:
        verbose_name = "Encomenda"
        verbose_name_plural = "Encomendas"
        ordering = ["-criado_em"]

    def __str__(self):
        return f"Encomenda de {self.cliente.nome_whatsapp or self.cliente.telefone}"

    @property
    def link_whatsapp(self) -> str:
        from .avisos import link_whatsapp
        return link_whatsapp(self.cliente.telefone, self.cliente.nome_whatsapp)


class EncomendaNatal(models.Model):
    """Ceia de Natal: substitui o caderno onde o restaurante anotava número, prazo e pedido.

    Nasce de dois jeitos: pelo bot (o cliente toca em "Ceia de Natal" e deixa nome e
    endereço) ou pelo painel (pedido feito no balcão ou por telefone). Não vira Pedido
    porque preço, itens e sinal são combinados na conversa, caso a caso.
    """

    class Status(models.TextChoices):
        NOVO = "NOVO", "Novo — entrar em contato"
        AGUARDANDO_SINAL = "AGUARDANDO_SINAL", "Aguardando sinal"
        EM_CONTATO = "EM_CONTATO", "Em contato"
        RESERVADO = "RESERVADO", "Reservado"
        ENTREGUE = "ENTREGUE", "Entregue"
        CANCELADO = "CANCELADO", "Cancelado"

    class Origem(models.TextChoices):
        BOT = "BOT", "WhatsApp (bot)"
        PAINEL = "PAINEL", "Anotado no painel"

    class Recebe(models.TextChoices):
        ENTREGA = "ENTREGA", "Entrega"
        RETIRADA = "RETIRADA", "Retirada na loja"

    nome = models.CharField("Nome", max_length=120)
    telefone = models.CharField("WhatsApp / telefone", max_length=20, db_index=True,
                                help_text="ℹ️ Com DDD. Ex.: 21 98765-4321")
    endereco = models.TextField("Endereço", blank=True)
    recebe = models.CharField("Como recebe", max_length=10, choices=Recebe.choices,
                              default=Recebe.ENTREGA)
    pedido = models.TextField("Pedido", blank=True,
                              help_text="ℹ️ O que foi encomendado, com quantidades. Ex.: 1 Chester, "
                                        "2kg de salpicão, 1 farofa")
    data_entrega = models.DateField("Dia da entrega", null=True, blank=True)
    horario = models.CharField("Horário", max_length=40, blank=True,
                               help_text="ℹ️ Ex.: 18h, entre 17h e 19h")
    valor_total = models.DecimalField("Valor total", max_digits=9, decimal_places=2,
                                      null=True, blank=True)
    valor_pago = models.DecimalField("Já pago (sinal)", max_digits=9, decimal_places=2,
                                     default=Decimal("0.00"))
    status = models.CharField("Situação", max_length=20, choices=Status.choices,
                              default=Status.NOVO, db_index=True)
    itens = models.JSONField("Itens (bot)", default=list, blank=True, editable=False)
    sinal_valor = models.DecimalField("Sinal", max_digits=8, decimal_places=2,
                                      default=Decimal("50.00"))
    forma_sinal = models.CharField("Sinal pago por", max_length=8, blank=True,
                                   choices=[("PIX", "Pix pelo WhatsApp"), ("LOJA", "Na loja")])
    sinal_pago_em = models.DateTimeField("Sinal pago em", null=True, blank=True)
    sinal_cobranca_id = models.CharField(max_length=80, blank=True, editable=False, db_index=True)
    sinal_pix = models.TextField(blank=True, editable=False)
    # Mesma fila do programa da impressora que imprime os pedidos: o que entra de
    # madrugada sai quando o PC da loja liga.
    na_fila_impressao = models.BooleanField("Na fila da impressora", default=False, db_index=True)
    impressa_em = models.DateTimeField("Comanda impressa em", null=True, blank=True)
    observacoes = models.TextField("Observações", blank=True)
    origem = models.CharField("Veio de", max_length=8, choices=Origem.choices,
                              default=Origem.PAINEL, editable=False)
    criado_em = models.DateTimeField("Registrada em", auto_now_add=True, db_index=True)
    atualizado_em = models.DateTimeField("Atualizada em", auto_now=True)

    class Meta:
        verbose_name = "Encomenda de Natal e Ano Novo"
        verbose_name_plural = "Encomendas de Natal e Ano Novo"
        ordering = ["data_entrega", "-criado_em"]

    def __str__(self):
        return f"Ceia de {self.nome}"

    def save(self, *args, **kwargs):
        # Anotado à mão vem "21 98765-4321"; o link do WhatsApp precisa do 55 na frente.
        d = "".join(c for c in self.telefone or "" if c.isdigit())
        if len(d) in (10, 11):
            d = "55" + d
        self.telefone = d or self.telefone
        super().save(*args, **kwargs)

    @property
    def falta_pagar(self):
        if self.valor_total is None:
            return None
        return max(self.valor_total - (self.valor_pago or 0), Decimal("0.00"))

    @property
    def link_whatsapp(self) -> str:
        from .avisos import link_whatsapp
        return link_whatsapp(self.telefone, self.nome)


class LogMensagem(models.Model):
    """Histórico do bate-papo (cliente x bot), para o lojista acompanhar a conversa."""

    class Direcao(models.TextChoices):
        ENTRADA = "IN", "Cliente"
        SAIDA = "OUT", "Bot"

    telefone = models.CharField("Telefone", max_length=20, db_index=True)
    direcao = models.CharField("De quem", max_length=3, choices=Direcao.choices)
    texto = models.TextField("Mensagem")
    criado_em = models.DateTimeField("Quando", auto_now_add=True)

    class Meta:
        verbose_name = "Mensagem da conversa"
        verbose_name_plural = "Mensagens da conversa"
        ordering = ["criado_em"]

    def __str__(self):
        return f"{self.telefone} {self.get_direcao_display()}: {self.texto[:40]}"


class Pedido(models.Model):
    class Status(models.TextChoices):
        AGUARDANDO_PAGAMENTO = "AGUARDANDO_PAGAMENTO", "Aguardando pagamento"
        PREPARANDO = "PREPARANDO", "Preparando"
        ENVIADO = "ENVIADO", "Saiu para Entrega"
        CONCLUIDO = "CONCLUIDO", "Concluído"
        CANCELADO = "CANCELADO", "Cancelado"

    class TipoEntrega(models.TextChoices):
        ENTREGA = "ENTREGA", "Entrega em domicílio"
        RETIRADA = "RETIRADA", "Retirada na loja"

    class FormaPagamento(models.TextChoices):
        PIX = "PIX", "Pix (antes de preparar)"
        CARTAO = "CARTAO", "Cartão na entrega"

    class Canal(models.TextChoices):
        CLIENTE = "CLIENTE", "Cliente"
        LOJISTA = "LOJISTA", "Lojista (shopping)"

    cliente = models.ForeignKey(
        Cliente, on_delete=models.PROTECT, related_name="pedidos", verbose_name="Cliente"
    )
    status = models.CharField(
        "Status", max_length=30, choices=Status.choices,
        default=Status.AGUARDANDO_PAGAMENTO, db_index=True,
    )
    valor_total = models.DecimalField(
        "Valor total", max_digits=10, decimal_places=2, default=Decimal("0.00")
    )

    # Entrega
    endereco_entrega = models.TextField("Endereço de entrega", blank=True)
    bairro = models.CharField("Bairro", max_length=120, blank=True)
    cep = models.CharField("CEP", max_length=9, blank=True)
    taxa_entrega = models.DecimalField(
        "Taxa de entrega", max_digits=8, decimal_places=2, default=Decimal("0.00"),
        help_text="Somada ao Pix do cliente. O restaurante repassa ao entregador.",
    )
    observacoes = models.TextField("Observações gerais", blank=True)

    # Encomenda agendada para uma data futura (opção 3 do menu). Vazio = pedido para hoje.
    data_agendada = models.DateField(
        "Agendada para", null=True, blank=True,
        help_text="Preenchido quando é uma encomenda para outro dia.",
    )
    hora_agendada = models.TimeField(
        "Horário da encomenda", null=True, blank=True,
        help_text="Preenchido com o horário solicitado pelo cliente.",
    )
    tipo_entrega = models.CharField(
        "Como vai receber", max_length=20, choices=TipoEntrega.choices, default=TipoEntrega.ENTREGA
    )

    # Lojista: venda para as lojas dos shoppings vizinhos. Mesmo preço do cliente,
    # taxa de entrega menor, e o destino é uma loja e não uma rua — por isso o
    # endereço fica nestes campos e não em endereco_entrega.
    canal = models.CharField(
        "Canal", max_length=10, choices=Canal.choices, default=Canal.CLIENTE, db_index=True,
    )
    ponto_lojista = models.ForeignKey(
        "PontoLojista", on_delete=models.PROTECT, null=True, blank=True,
        related_name="pedidos", verbose_name="Shopping",
    )
    loja_lojista = models.CharField(
        "Loja", max_length=120, blank=True,
        help_text="Nome/número da loja dentro do shopping, para o entregador achar.",
    )

    # Integração Asaas
    forma_pagamento = models.CharField(
        "Forma de pagamento", max_length=10, choices=FormaPagamento.choices,
        default=FormaPagamento.PIX,
        help_text="Cartão = o pedido já vai para a cozinha e a maquininha vai junto na entrega.",
    )
    pago_em = models.DateTimeField(
        "Pago em", null=True, blank=True,
        help_text="Preenchido quando o pagamento e confirmado. Vazio = ainda nao pago.",
    )
    asaas_cobranca_id = models.CharField("ID da cobrança (Asaas)", max_length=60, blank=True, db_index=True)
    asaas_pix_copia_cola = models.TextField("Pix Copia e Cola", blank=True)

    # Impressão automática da comanda
    comanda_impressa = models.BooleanField("Comanda impressa", default=False)
    impressa_em = models.DateTimeField("Impressa em", null=True, blank=True)

    criado_em = models.DateTimeField("Criado em", auto_now_add=True, db_index=True)
    atualizado_em = models.DateTimeField("Atualizado em", auto_now=True)

    class Meta:
        verbose_name = "Pedido"
        verbose_name_plural = "Pedidos"
        ordering = ["-criado_em"]

    def __str__(self):
        return f"Pedido #{self.pk} - {self.cliente.telefone} - {self.get_status_display()}"

    def recalcular_total(self):
        total = sum((item.subtotal for item in self.itens.all()), Decimal("0.00"))
        self.valor_total = total.quantize(CENTAVO, rounding=ROUND_HALF_UP)
        return self.valor_total

    @property
    def valor_a_cobrar(self):
        """Quanto o cliente paga no Pix: produtos + taxa de entrega.

        `valor_total` continua sendo só os produtos (relatórios e admin dependem
        disso); a taxa entra apenas no que é cobrado, e o restaurante repassa ao
        entregador.
        """
        taxa = self.taxa_entrega or Decimal("0.00")
        return (self.valor_total + taxa).quantize(CENTAVO, rounding=ROUND_HALF_UP)


class PontoLojista(models.Model):
    """Shopping para onde o restaurante entrega direto nas lojas.

    Fica em tabela e não no código porque o Leandro vai acrescentar outros, e cada
    um pode ter a sua taxa — o Millennium é o próprio prédio do restaurante, o Rio
    Design é o vizinho de porta.
    """

    nome = models.CharField(
        "Nome", max_length=24,
        help_text="ℹ️ Como aparece para o lojista. O WhatsApp corta em 24 letras.",
    )
    endereco = models.CharField(
        "Endereço", max_length=72, blank=True,
        help_text="ℹ️ Aparece embaixo do nome, como referência. Até 72 letras.",
    )
    taxa_entrega = models.DecimalField(
        "Taxa de entrega", max_digits=8, decimal_places=2, default=Decimal("2.90"),
        help_text="ℹ️ Frete cobrado dos lojistas deste ponto.",
    )
    ativo = models.BooleanField(
        "Ativo", default=True, help_text="ℹ️ Desmarque para parar de atender sem apagar.",
    )
    ordem = models.PositiveIntegerField("Ordem", default=0, help_text="ℹ️ 0 aparece primeiro.")

    class Meta:
        verbose_name = "Ponto de entrega (lojista)"
        verbose_name_plural = "Pontos de entrega (lojista)"
        ordering = ["ordem", "nome"]

    def __str__(self):
        return self.nome


class ItemPedido(models.Model):
    """Um item do pedido. Pode ser um prato montado (por peso) ou um item de
    preço fixo (bebida, sobremesa, sanduíche, sopa)."""

    class Modo(models.TextChoices):
        COMPLETA = "COMPLETA", "Refeição completa"
        PROTEINA = "PROTEINA", "Só proteína"
        GUARNICAO = "GUARNICAO", "Só guarnição"
        FIXO = "FIXO", "Item avulso (preço fixo)"

    pedido = models.ForeignKey(
        Pedido, on_delete=models.CASCADE, related_name="itens", verbose_name="Pedido"
    )
    modo = models.CharField("Modo", max_length=10, choices=Modo.choices, default=Modo.FIXO)
    produto = models.ForeignKey(
        "cardapio.Produto", on_delete=models.PROTECT, related_name="itens_pedido",
        verbose_name="Produto / Proteína",
    )
    peso_g = models.PositiveIntegerField(
        "Peso (g)", null=True, blank=True, help_text="Para pratos por peso (300/500/700/1000g)."
    )
    variacao = models.CharField(
        "Variação", max_length=40, blank=True,
        help_text="Faixa/tamanho escolhido (ex.: 500ml, Pão Brioche).",
    )
    quantidade = models.PositiveIntegerField("Quantidade", default=1)
    preco_unitario = models.DecimalField(
        "Preço unitário", max_digits=8, decimal_places=2, default=Decimal("0.00"),
        help_text="Congelado no momento do pedido (proteína/base, sem adicionais).",
    )
    observacoes = models.CharField(
        "Observações", max_length=200, blank=True, help_text="Ex.: sem cebola, bem passado."
    )

    class Meta:
        verbose_name = "Item do Pedido"
        verbose_name_plural = "Itens do Pedido"

    def __str__(self):
        if self.modo == self.Modo.FIXO:
            extra = f" ({self.variacao})" if self.variacao else ""
            return f"{self.quantidade}x {self.produto.nome}{extra}"
        return f"{self.get_modo_display()} {self.peso_g or '?'}g - {self.produto.nome}"

    @property
    def total_adicionais(self) -> Decimal:
        return sum((a.preco_adicional for a in self.acompanhamentos.all()), Decimal("0.00"))

    @property
    def subtotal(self) -> Decimal:
        base = (self.preco_unitario + self.total_adicionais) * self.quantidade
        return base.quantize(CENTAVO, rounding=ROUND_HALF_UP)


class ItemAcompanhamento(models.Model):
    """Acompanhamento escolhido para um prato montado (até N por item)."""

    item_pedido = models.ForeignKey(
        ItemPedido, on_delete=models.CASCADE, related_name="acompanhamentos", verbose_name="Item"
    )
    produto = models.ForeignKey(
        "cardapio.Produto", on_delete=models.PROTECT, related_name="usado_como_acompanhamento",
        verbose_name="Acompanhamento",
    )
    preco_adicional = models.DecimalField(
        "Adicional", max_digits=8, decimal_places=2, default=Decimal("0.00")
    )

    class Meta:
        verbose_name = "Acompanhamento"
        verbose_name_plural = "Acompanhamentos"

    def __str__(self):
        return self.produto.nome


# ===================== Mensagens do bot (editáveis) =====================
class ChaveMensagem(models.TextChoices):
    BOAS_VINDAS = "BOAS_VINDAS", "Boas-vindas / saudação"
    AREA_ATENDIMENTO = "AREA_ATENDIMENTO", "Área de atendimento (resumo)"
    PEDIR_BAIRRO = "PEDIR_BAIRRO", "Pedir bairro"
    FORA_AREA = "FORA_AREA", "Fora da área de entrega"
    PEDIR_RUA = "PEDIR_RUA", "Pedir rua/endereço"
    PEDIR_CEP = "PEDIR_CEP", "Pedir CEP"
    CEP_INVALIDO = "CEP_INVALIDO", "CEP ilegível"
    AGUARDANDO_PAGAMENTO = "AGUARDANDO_PAGAMENTO", "Aguardando pagamento"
    PAGAMENTO_CONFIRMADO = "PAGAMENTO_CONFIRMADO", "Pagamento confirmado"
    ANUNCIO_PROMO = "ANUNCIO_PROMO", "Anúncio de promoção"
    PEDIR_ENDERECO_COMPLETO = "PEDIR_ENDERECO_COMPLETO", "Pedir endereço completo (fechamento)"
    ENCOMENDA_EM_BREVE = "ENCOMENDA_EM_BREVE", "Encomenda futura (em breve)"
    MONTAR_REFEICAO = "MONTAR_REFEICAO", "Início montagem refeição"
    ESCOLHER_PROTEINA = "ESCOLHER_PROTEINA", "Escolher proteína"
    ESCOLHER_ACOMPANHAMENTOS = "ESCOLHER_ACOMPANHAMENTOS", "Escolher acompanhamentos"
    PEDIR_MAIS = "PEDIR_MAIS", "Pedir mais itens?"
    RESUMO_CARRINHO = "RESUMO_CARRINHO", "Resumo do carrinho"
    PERGUNTAR_ADICIONAR = "PERGUNTAR_ADICIONAR", "O que adicionar?"
    PEDIR_DATA_ENCOMENDA = "PEDIR_DATA_ENCOMENDA", "Pedir data da encomenda"
    ENCOMENDA_AGENDADA = "ENCOMENDA_AGENDADA", "Encomenda agendada"
    ENCOMENDA_CONTATO = "ENCOMENDA_CONTATO", "Encomenda — entraremos em contato"
    DATA_INVALIDA = "DATA_INVALIDA", "Data inválida"
    # Novos botões e menus
    BTN_MENU_REFEICAO = "BTN_MENU_REFEICAO", "Menu: Montar refeição"
    BTN_MENU_REFEICAO_ENC = "BTN_MENU_REFEICAO_ENC", "Menu: Montar refeição (Encomenda)"
    BTN_MENU_GRANDES = "BTN_MENU_GRANDES", "Menu: Grandes porções"
    BTN_MENU_GRANDES_ENC = "BTN_MENU_GRANDES_ENC", "Menu: Grandes porções (Encomenda)"
    BTN_MENU_ENCOMENDA = "BTN_MENU_ENCOMENDA", "Menu: Encomenda outro dia"
    BTN_MENU_SANDUICHES = "BTN_MENU_SANDUICHES", "Menu: Sanduíches"
    BTN_MENU_SOPAS = "BTN_MENU_SOPAS", "Menu: Sopas"
    BTN_MENU_NATAL = "BTN_MENU_NATAL", "Menu: Ceia de Natal"
    CEIA_PEDIR_NOME = "CEIA_PEDIR_NOME", "Ceia de Natal: pedir nome"
    CEIA_PEDIR_ENDERECO = "CEIA_PEDIR_ENDERECO", "Ceia de Natal: pedir endereço"
    CEIA_REGISTRADA = "CEIA_REGISTRADA", "Ceia de Natal: interesse registrado"
    BTN_TIPO_PROTEINA = "BTN_TIPO_PROTEINA", "Botão: Grande porção de Proteína"
    BTN_TIPO_GUARNICAO = "BTN_TIPO_GUARNICAO", "Botão: Grande porção de Guarnição"
    BTN_ADD_OUTRA_GRANDE = "BTN_ADD_OUTRA_GRANDE", "Botão: Outra grande porção"
    DESC_ADD_OUTRA_GRANDE = "DESC_ADD_OUTRA_GRANDE", "Desc: Outra grande porção"
    BTN_ADD_REFEICAO = "BTN_ADD_REFEICAO", "Botão: Nova refeição"
    DESC_ADD_REFEICAO = "DESC_ADD_REFEICAO", "Desc: Nova refeição"
    BTN_ADD_BEBIDA = "BTN_ADD_BEBIDA", "Botão: Bebida"
    DESC_ADD_BEBIDA = "DESC_ADD_BEBIDA", "Desc: Bebida"
    BTN_ADD_SOBREMESA = "BTN_ADD_SOBREMESA", "Botão: Sobremesa"
    DESC_ADD_SOBREMESA = "DESC_ADD_SOBREMESA", "Desc: Sobremesa"
    BTN_ADD_FECHAR = "BTN_ADD_FECHAR", "Botão: Finalizar pedido"
    DESC_ADD_FECHAR = "DESC_ADD_FECHAR", "Desc: Finalizar pedido"
    BTN_CARRINHO_ADICIONAR = "BTN_CARRINHO_ADICIONAR", "Botão: Carrinho Adicionar"
    BTN_CARRINHO_FECHAR = "BTN_CARRINHO_FECHAR", "Botão: Carrinho Fechar"
    BTN_CONFIRMAR_SIM = "BTN_CONFIRMAR_SIM", "Botão: Confirmar Sim"
    BTN_CONFIRMAR_CORRIGIR = "BTN_CONFIRMAR_CORRIGIR", "Botão: Confirmar Corrigir"


# Textos padrão (fallback) caso não haja cadastro no banco. {bairro} é substituído.
MENSAGENS_PADRAO = {
    "BOAS_VINDAS": (
        "Olá! Que bom que você falou com o Big Kilo 🍽️\n"
        "Vamos montar seu pedido com calma — eu te guio passo a passo."
    ),
    "AREA_ATENDIMENTO": "Novo Leblon e arredores (Barra da Tijuca)",
    "PEDIR_BAIRRO": "Para começar, informe seu bairro:",
    "FORA_AREA": "Poxa, infelizmente ainda não entregamos nesse CEP. 😕 Obrigado pelo contato!",
    "PEDIR_RUA": "Ótimo, atendemos {bairro}! Agora envie a *rua, número e complemento*.",
    "PEDIR_CEP": "Para a entrega, informe seu *CEP* (só os números, ex.: 22790000):",
    # So dispara quando o bot NAO CONSEGUIU LER o numero. Dizer "fora da area" aqui
    # mandava embora quem estava dentro e so digitou com espaco.
    "CEP_INVALIDO": "Não consegui entender esse CEP. 🤔 Digite os 8 números, por exemplo: 22793276",
    "PEDIR_ENDERECO_COMPLETO": (
        "Quase lá! 🏠\n"
        "Informe seu *endereço completo* para entrega: rua, número, complemento e referência."
    ),
    "ENCOMENDA_EM_BREVE": (
        "Agendar encomenda para outro dia estará disponível em breve! 📅\n"
        "Por enquanto, escolha uma refeição para hoje no menu."
    ),
    "PEDIR_DATA_ENCOMENDA": (
        "Vamos agendar sua encomenda! 📅\n"
        "Para que *dia* você quer? Envie no formato dia/mês (ex.: 25/12)."
    ),
    "DATA_INVALIDA": (
        "Não entendi a data. 😕 Envie no formato dia/mês (ex.: 25/12) — precisa ser uma data futura."
    ),
    "ENCOMENDA_AGENDADA": (
        "Encomenda anotada para *{data}*! 📅\n"
        "Agora monte seu pedido normalmente no menu abaixo."
    ),
    "ENCOMENDA_CONTATO": (
        "Perfeito! 📅 Para *encomendas*, um de nossos atendentes vai falar com você aqui pelo "
        "WhatsApp para combinar tudo (itens, data, horário e pagamento) da melhor forma.\n\n"
        "Já anotamos seu interesse — em breve entramos em contato com você! 🙌"
    ),
    "MONTAR_REFEICAO": "Vamos montar sua refeição! Toque em *Escolher peso* e selecione o tamanho:",
    "ESCOLHER_PROTEINA": "Escolha a *proteína* na lista abaixo:",
    "ESCOLHER_ACOMPANHAMENTOS": "Escolha os acompanhamentos (mínimo 1, máximo {lim}).",
    "PEDIR_MAIS": "Quer adicionar *mais alguma coisa* ao pedido?",
    "ESCOLHER_PAGAMENTO": "Como você prefere pagar?",
    "RESUMO_CARRINHO": "Confira seu pedido abaixo e escolha uma opção:",
    "PERGUNTAR_ADICIONAR": "Quer incluir *bebida*, *sobremesa* ou *outra refeição*?",
    "AGUARDANDO_PAGAMENTO": "Estamos aguardando a confirmação do seu pagamento. 🙂",
    "PAGAMENTO_CONFIRMADO": "Oi {nome}, tudo bem? Sua comida já está a caminho. 😉",
    "ANUNCIO_PROMO": "🎁 Temos promoções hoje! Confira no cardápio.",
    "BTN_MENU_REFEICAO": "Montar refeição completa",
    "BTN_MENU_REFEICAO_ENC": "Montar refeição completa (Mínimo 1kg)",
    "BTN_MENU_GRANDES": "Grandes porções",
    "BTN_MENU_GRANDES_ENC": "Grandes porções (1kg)",
    "BTN_MENU_ENCOMENDA": "Encomenda outro dia",
    "BTN_MENU_SANDUICHES": "Sanduíches",
    "BTN_MENU_SOPAS": "Sopas",
    "BTN_MENU_NATAL": "🎄 Natal e Ano Novo",
    "CEIA_PEDIR_NOME": (
        "🎄 Que bom que você quer a *Ceia de Natal* do Big Kilo!\n\n"
        "Para registrar seu interesse, me diga seu *nome completo*:"
    ),
    "CEIA_PEDIR_ENDERECO": (
        "Obrigado, {nome}! Agora me passe o *endereço de entrega* "
        "(rua, número, complemento e bairro):"
    ),
    "CEIA_REGISTRADA": (
        "🎄 Registramos seu interesse, {nome}!\n\n"
        "Em breve entraremos em contato para envio da tabela de preços e condições "
        "para a reserva.\n\nObrigado pelo contato! 😊"
    ),
    "BTN_TIPO_PROTEINA": "Proteína",
    "BTN_TIPO_GUARNICAO": "Guarnição / Acompanhamento",
    "BTN_ADD_OUTRA_GRANDE": "Outra grande porção",
    "DESC_ADD_OUTRA_GRANDE": "Adicionar mais porções",
    "BTN_ADD_REFEICAO": "Adicionar outro item",
    "DESC_ADD_REFEICAO": "Ver o cardápio completo",
    "BTN_ADD_BEBIDA": "Bebida",
    "DESC_ADD_BEBIDA": "Refrigerante, suco...",
    "BTN_ADD_SOBREMESA": "Sobremesa",
    "DESC_ADD_SOBREMESA": "Doces e sobremesas",
    "BTN_ADD_FECHAR": "Só isso",
    "DESC_ADD_FECHAR": "Finalizar pedido agora",
    "BTN_CARRINHO_ADICIONAR": "Adicionar mais itens",
    "BTN_CARRINHO_FECHAR": "Fechar pedido",
    "BTN_CONFIRMAR_SIM": "Sim, está correto",
    "BTN_CONFIRMAR_CORRIGIR": "Corrigir",
}


# Ordem do fluxo + "quando aparece" (para a tela de edição interativa).
FLUXO_ETAPAS = [
    ("BOAS_VINDAS", "No início, quando o cliente manda a 1ª mensagem."),
    ("AREA_ATENDIMENTO", "Texto curto da área de entrega, mostrado na saudação."),
    ("PEDIR_CEP", "Logo após a saudação — validação de área."),
    ("FORA_AREA", "Quando o CEP está fora da área de entrega."),
    ("CEP_INVALIDO", "Quando o bot não consegue ler o CEP digitado."),
    ("ANUNCIO_PROMO", "Ao entrar no menu, se houver promoção ativa."),
    ("MONTAR_REFEICAO", "Ao iniciar montagem de refeição completa."),
    ("ESCOLHER_PROTEINA", "Ao escolher proteína."),
    ("ESCOLHER_ACOMPANHAMENTOS", "Ao escolher acompanhamentos."),
    ("PEDIR_ENDERECO_COMPLETO", "Ao fechar o pedido — endereço completo."),
    ("PEDIR_MAIS", "Ao perguntar se quer adicionar mais ao pedido."),
    ("RESUMO_CARRINHO", "Resumo do carrinho após cada item adicionado."),
    ("PERGUNTAR_ADICIONAR", "Ao oferecer bebida, sobremesa ou outra refeição."),
    ("ENCOMENDA_CONTATO", "Opção 3 (Encomenda) — avisa que um atendente vai falar com o cliente."),
    ("PEDIR_DATA_ENCOMENDA", "Opção 3 — pede a data da encomenda futura (modo agendamento no bot)."),
    ("ENCOMENDA_AGENDADA", "Depois que o cliente informa a data da encomenda (modo agendamento)."),
    ("AGUARDANDO_PAGAMENTO", "Enquanto aguarda o pagamento do Pix."),
    ("PAGAMENTO_CONFIRMADO", "Quando o pagamento é confirmado."),
    ("BTN_MENU_REFEICAO", "Botão no menu principal: Montar refeição."),
    ("BTN_MENU_REFEICAO_ENC", "Botão no menu principal: Montar refeição (p/ Encomenda)."),
    ("BTN_MENU_GRANDES", "Botão no menu principal: Grandes porções."),
    ("BTN_MENU_GRANDES_ENC", "Botão no menu principal: Grandes porções (p/ Encomenda)."),
    ("BTN_MENU_ENCOMENDA", "Botão no menu principal: Encomenda outro dia."),
    ("BTN_MENU_SANDUICHES", "Botão no menu principal: Sanduíches."),
    ("BTN_MENU_SOPAS", "Botão no menu principal: Sopas."),
    ("BTN_MENU_NATAL", "Botão no menu principal: Ceia de Natal (some depois do prazo)."),
    ("CEIA_PEDIR_NOME", "Ao tocar em Ceia de Natal, junto com a foto — pede o nome."),
    ("CEIA_PEDIR_ENDERECO", "Ceia de Natal — depois do nome, pede o endereço."),
    ("CEIA_REGISTRADA", "Ceia de Natal — interesse registrado em Encomendas de Natal."),
    ("BTN_TIPO_PROTEINA", "Botão: Escolher grande porção de proteína."),
    ("BTN_TIPO_GUARNICAO", "Botão: Escolher grande porção de guarnição."),
    ("BTN_ADD_OUTRA_GRANDE", "Botão adicionar: Outra grande porção."),
    ("DESC_ADD_OUTRA_GRANDE", "Descrição no adicionar: Outra grande porção."),
    ("BTN_ADD_REFEICAO", "Botão adicionar: Nova refeição."),
    ("DESC_ADD_REFEICAO", "Descrição no adicionar: Nova refeição."),
    ("BTN_ADD_BEBIDA", "Botão adicionar: Bebida."),
    ("DESC_ADD_BEBIDA", "Descrição no adicionar: Bebida."),
    ("BTN_ADD_SOBREMESA", "Botão adicionar: Sobremesa."),
    ("DESC_ADD_SOBREMESA", "Descrição no adicionar: Sobremesa."),
    ("BTN_ADD_FECHAR", "Botão adicionar: Só isso/Finalizar."),
    ("DESC_ADD_FECHAR", "Descrição no adicionar: Só isso/Finalizar."),
    ("BTN_CARRINHO_ADICIONAR", "Botão resumo carrinho: Adicionar mais."),
    ("BTN_CARRINHO_FECHAR", "Botão resumo carrinho: Fechar pedido."),
    ("BTN_CONFIRMAR_SIM", "Botão confirmação: Sim, está correto."),
    ("BTN_CONFIRMAR_CORRIGIR", "Botão confirmação: Corrigir."),
]
# Variáveis obrigatórias por mensagem (não podem ser removidas pelo lojista).
VARIAVEIS_MENSAGEM = {
    "ESCOLHER_ACOMPANHAMENTOS": ["{lim}"],
    "ENCOMENDA_AGENDADA": ["{data}"],
}
# Explicação de cada variável (mostrada na tela de edição).
VARIAVEIS_DESC = {
    "{nome}": "primeiro nome do cliente (ex.: Leandro)",
    "{bairro}": "nome do bairro (ex.: Novo Leblon)",
    "{lim}": "quantidade máxima de acompanhamentos (ex.: 4)",
    "{data}": "data da encomenda (ex.: 25/12)",
}
# Amostras para preview no editor de fluxo.
PREVIEW_AMOSTRAS = {"{nome}": "Leandro", "{bairro}": "Novo Leblon", "{lim}": "4", "{data}": "25/12"}

# Agrupamento visual no editor de fluxo.
FLUXO_GRUPOS = [
    ("começo", "Começo do atendimento", ["BOAS_VINDAS", "AREA_ATENDIMENTO", "PEDIR_CEP", "FORA_AREA", "CEP_INVALIDO", "ANUNCIO_PROMO"]),
    ("cardapio", "Montagem do prato", ["MONTAR_REFEICAO", "ESCOLHER_PROTEINA", "ESCOLHER_ACOMPANHAMENTOS"]),
    ("carrinho", "Carrinho e fechamento", ["RESUMO_CARRINHO", "PERGUNTAR_ADICIONAR", "PEDIR_MAIS", "PEDIR_ENDERECO_COMPLETO"]),
    ("encomenda", "Encomenda futura", ["ENCOMENDA_CONTATO", "PEDIR_DATA_ENCOMENDA", "ENCOMENDA_AGENDADA"]),
    ("natal", "Ceia de Natal", ["CEIA_PEDIR_NOME", "CEIA_PEDIR_ENDERECO", "CEIA_REGISTRADA"]),
    ("pagamento", "Pagamento", ["AGUARDANDO_PAGAMENTO", "PAGAMENTO_CONFIRMADO"]),
    ("botoes_menu", "Títulos dos Menus e Botões Principais", [
        "BTN_MENU_REFEICAO", "BTN_MENU_REFEICAO_ENC", "BTN_MENU_GRANDES", "BTN_MENU_GRANDES_ENC",
        "BTN_MENU_ENCOMENDA", "BTN_MENU_SANDUICHES", "BTN_MENU_SOPAS", "BTN_MENU_NATAL",
        "BTN_TIPO_PROTEINA", "BTN_TIPO_GUARNICAO"
    ]),
    ("botoes_add", "Títulos de Carrinho e Adicionais", [
        "BTN_CARRINHO_ADICIONAR", "BTN_CARRINHO_FECHAR", "BTN_ADD_OUTRA_GRANDE", "DESC_ADD_OUTRA_GRANDE",
        "BTN_ADD_REFEICAO", "DESC_ADD_REFEICAO", "BTN_ADD_BEBIDA", "DESC_ADD_BEBIDA",
        "BTN_ADD_SOBREMESA", "DESC_ADD_SOBREMESA", "BTN_ADD_FECHAR", "DESC_ADD_FECHAR"
    ]),
    ("botoes_confirma", "Botões de Confirmação", [
        "BTN_CONFIRMAR_SIM", "BTN_CONFIRMAR_CORRIGIR"
    ])
]


class PerfilFluxo(models.Model):
    """Conjunto de textos do fluxo (um 'tema' de conversa). Ative um por vez,
    como um cardápio. O fluxo (saudação→pedido→pagamento) é sempre o mesmo;
    muda apenas o texto das mensagens."""

    nome = models.CharField("Nome", max_length=100, help_text="ℹ️ Ex.: Padrão, Natal, Tom descontraído.")
    ativo = models.BooleanField("Ativo", default=False, help_text="ℹ️ Só um perfil fica ativo por vez.")
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)

    class Meta:
        verbose_name = "Fluxo de mensagens"
        verbose_name_plural = "Fluxos de mensagem"
        ordering = ["-ativo", "nome"]

    def __str__(self):
        return self.nome + (" (ativo)" if self.ativo else "")

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.ativo:  # garante um único perfil ativo
            PerfilFluxo.objects.exclude(pk=self.pk).filter(ativo=True).update(ativo=False)

    @classmethod
    def ativo_atual(cls):
        return cls.objects.filter(ativo=True).first()

    @classmethod
    def ensure_perfil_padrao(cls):
        """Garante um fluxo ativo com mensagens padrão (instalação zerada)."""
        ativo = cls.objects.filter(ativo=True).first()
        if ativo and ativo.mensagens.exists():
            return ativo
        perfil, _ = cls.objects.get_or_create(nome="Padrão", defaults={"ativo": True})
        for chave, _quando in FLUXO_ETAPAS:
            texto = MENSAGENS_PADRAO.get(chave, "")
            if texto:
                MensagemFluxo.objects.update_or_create(
                    perfil=perfil, chave=chave, defaults={"texto": texto},
                )
        if not perfil.ativo:
            perfil.ativo = True
            perfil.save(update_fields=["ativo"])
        return perfil

    def texto_de(self, chave):
        mf = self.mensagens.filter(chave=chave).first()
        return mf.texto if mf else MENSAGENS_PADRAO.get(chave, "")


class MensagemFluxo(models.Model):
    """Texto de uma etapa dentro de um perfil de fluxo."""

    perfil = models.ForeignKey(
        PerfilFluxo, on_delete=models.CASCADE, related_name="mensagens", verbose_name="Perfil"
    )
    chave = models.CharField("Etapa", max_length=30, choices=ChaveMensagem.choices)
    texto = models.TextField("Texto")

    class Meta:
        verbose_name = "Mensagem do fluxo"
        verbose_name_plural = "Mensagens do fluxo"
        unique_together = ("perfil", "chave")

    def __str__(self):
        return f"{self.perfil.nome} · {self.get_chave_display()}"


class MensagemCliente(models.Model):
    """Sobrescreve uma mensagem só para um contato específico."""

    cliente = models.ForeignKey(
        Cliente, on_delete=models.CASCADE, related_name="mensagens", verbose_name="Cliente"
    )
    chave = models.CharField("Etapa", max_length=30, choices=ChaveMensagem.choices)
    texto = models.TextField("Texto personalizado")

    class Meta:
        verbose_name = "Mensagem personalizada"
        verbose_name_plural = "Mensagens personalizadas"
        unique_together = ("cliente", "chave")

    def __str__(self):
        return f"{self.cliente.telefone} · {self.get_chave_display()}"


class PromocaoExclusiva(models.Model):
    """Promoção vinculada a um contato específico (desconto sobre o preço fixo)."""

    cliente = models.ForeignKey(
        Cliente, on_delete=models.CASCADE, related_name="promocoes", verbose_name="Cliente"
    )
    produto = models.ForeignKey(
        "cardapio.Produto", on_delete=models.CASCADE, related_name="promocoes_exclusivas",
        verbose_name="Produto", help_text="ℹ️ Funciona com itens de preço fixo (bebida, sanduíche, etc.).",
    )
    desconto_percentual = models.DecimalField("Desconto (%)", max_digits=5, decimal_places=2)
    mensagem = models.CharField(
        "Mensagem de anúncio", max_length=200, blank=True,
        help_text="ℹ️ Texto que o bot mostra no início para este contato. Ex.: 'Pra você: 20% no pudim! 🍮'",
    )
    data_inicio = models.DateField("Início", null=True, blank=True)
    data_fim = models.DateField("Fim", null=True, blank=True)
    ativo = models.BooleanField("Ativo", default=True)

    class Meta:
        verbose_name = "Promoção exclusiva"
        verbose_name_plural = "Promoções exclusivas"

    def __str__(self):
        return f"{self.cliente.telefone} · {self.produto.nome} ({self.desconto_percentual}%)"

    def vigente(self, momento=None) -> bool:
        if not self.ativo:
            return False
        hoje = (momento or timezone.localtime()).date()
        if self.data_inicio and hoje < self.data_inicio:
            return False
        if self.data_fim and hoje > self.data_fim:
            return False
        return True

    @property
    def preco(self):
        fator = (Decimal("100") - self.desconto_percentual) / Decimal("100")
        return (self.produto.preco * fator).quantize(CENTAVO, rounding=ROUND_HALF_UP)


# ===================== Helpers de mensagem e preço por contato =====================
def _primeiro_nome(cliente) -> str:
    """Só o primeiro nome: "Oi Leandro" soa melhor que o nome completo do WhatsApp."""
    bruto = (getattr(cliente, "nome_whatsapp", "") or "").strip()
    return bruto.split()[0] if bruto else ""


def mensagem(chave: str, cliente=None, perfil=None, **fmt) -> str:
    """Resolve o texto: personalizado do contato -> perfil (preview ou ativo) -> padrão.

    Se `perfil` for passado, usa esse fluxo (modo de teste), em vez do ativo.
    """
    texto = None
    if cliente is not None:
        mc = MensagemCliente.objects.filter(cliente=cliente, chave=chave).first()
        if mc:
            texto = mc.texto
    if texto is None:
        p = perfil or PerfilFluxo.ativo_atual()
        if p:
            mf = p.mensagens.filter(chave=chave).first()
            if mf:
                texto = mf.texto
    if texto is None:
        texto = MENSAGENS_PADRAO.get(chave, "")
    # {nome} vale em qualquer mensagem: é o dado que o bot sempre tem, porque o
    # WhatsApp manda o nome do perfil junto com a mensagem.
    fmt.setdefault("nome", _primeiro_nome(cliente))
    try:
        texto = texto.format(**fmt)
    except (KeyError, IndexError, ValueError):
        return texto
    # Cliente sem nome deixaria "Oi , tudo bem?" — cola a pontuação de volta.
    return re.sub(r"\s+([,.!?…])", r"\1", texto).strip()
    return texto


def promocoes_exclusivas_ativas(cliente, momento=None):
    if not cliente:
        return []
    return [p for p in cliente.promocoes.select_related("produto").all() if p.vigente(momento)]


def preco_para(produto, cliente, momento=None):
    """Preço de um item de preço fixo considerando promoção exclusiva do contato."""
    if cliente:
        pe = next(
            (p for p in promocoes_exclusivas_ativas(cliente, momento) if p.produto_id == produto.id),
            None,
        )
        if pe:
            return pe.preco
    return produto.preco_atual
