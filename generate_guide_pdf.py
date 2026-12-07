import os
import sys
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, KeepTogether, HRFlowable
)
from reportlab.pdfgen import canvas

PDF_PATH = "/home/diracai/Lab_Software/Danieli_Corus_LIMS_Core_Concepts_Explained.pdf"

class NumberedCanvas(canvas.Canvas):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.draw_page_decorations(num_pages)
            super().showPage()
        super().save()

    def draw_page_decorations(self, total_pages):
        self.saveState()
        # Header (Pages 2+)
        if self._pageNumber > 1:
            self.setFont("Helvetica-Bold", 8)
            self.setFillColor(colors.HexColor("#D75D36"))
            self.drawString(40, 762, "DANIELI CORUS")
            self.setFont("Helvetica", 8)
            self.setFillColor(colors.HexColor("#64748B"))
            self.drawString(110, 762, "• Refractory LIMS — Core Concepts & Workflow Guide")
            self.setStrokeColor(colors.HexColor("#E2E8F0"))
            self.setLineWidth(0.75)
            self.line(40, 755, 572, 755)

        # Footer (All pages)
        self.setStrokeColor(colors.HexColor("#E2E8F0"))
        self.setLineWidth(0.75)
        self.line(40, 42, 572, 42)

        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#64748B"))
        self.drawString(40, 30, "Danieli Corus India (DCRS) • Refractory Testing Laboratory • ISO/IEC 17025")
        
        page_str = f"Page {self._pageNumber} of {total_pages}"
        self.drawRightString(572, 30, page_str)
        self.restoreState()


def build_pdf():
    doc = SimpleDocTemplate(
        PDF_PATH,
        pagesize=letter,
        leftMargin=40,
        rightMargin=40,
        topMargin=50,
        bottomMargin=55
    )

    styles = getSampleStyleSheet()

    # Custom styles
    brand_dark = colors.HexColor("#111827")
    brand_orange = colors.HexColor("#D75D36")
    brand_teal = colors.HexColor("#0D9488")
    slate_dark = colors.HexColor("#1E293B")
    slate_text = colors.HexColor("#334155")
    slate_light = colors.HexColor("#F8FAFC")
    border_color = colors.HexColor("#CBD5E1")

    title_style = ParagraphStyle(
        'DocTitle',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=22,
        leading=26,
        textColor=brand_dark,
        spaceAfter=4
    )

    subtitle_style = ParagraphStyle(
        'DocSubTitle',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=11,
        leading=15,
        textColor=brand_orange,
        spaceAfter=15
    )

    h1_style = ParagraphStyle(
        'SectionH1',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=13,
        leading=16,
        textColor=brand_dark,
        spaceBefore=12,
        spaceAfter=6
    )

    body_style = ParagraphStyle(
        'BodyDark',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=9,
        leading=13,
        textColor=slate_text,
        spaceAfter=6
    )

    body_bold = ParagraphStyle(
        'BodyDarkBold',
        parent=body_style,
        fontName='Helvetica-Bold'
    )

    callout_text = ParagraphStyle(
        'CalloutText',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor("#1E293B")
    )

    th_style = ParagraphStyle(
        'THStyle',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8.5,
        leading=11,
        textColor=colors.white
    )

    td_style = ParagraphStyle(
        'TDStyle',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8,
        leading=11,
        textColor=slate_text
    )

    td_bold = ParagraphStyle(
        'TDBold',
        parent=td_style,
        fontName='Helvetica-Bold',
        textColor=brand_dark
    )

    story = []

    # 1. Header Banner
    story.append(Paragraph("DANIELI CORUS REFRACTORY LIMS", ParagraphStyle('SuperH', fontName='Helvetica-Bold', fontSize=9, textColor=brand_orange, leading=11)))
    story.append(Paragraph("Understanding Projects, Vendors &amp; Material Lots", title_style))
    story.append(Paragraph("A Plain-Language Guide to Refractory Quality Governance &amp; Batch Testing", subtitle_style))
    story.append(HRFlowable(width="100%", thickness=1.5, color=brand_orange, spaceBefore=0, spaceAfter=12))

    # 2. Executive Overview Box
    summary_html = (
        "<b>Executive Summary:</b> In blast furnace ironmaking and hot blast stoves, refractory bricks must withstand "
        "temperatures exceeding <b>1,500°C to 1,600°C</b> under high pressure and corrosive slag. "
        "A single defective brick can lead to catastrophic furnace breakthrough, multimillion-dollar downtime, or catastrophic injury. "
        "The Danieli Corus LIMS tracks bricks from raw manufacture to laboratory certification using a strict 3-tier hierarchy: "
        "<b>Project &rarr; Vendor &rarr; Material Lot &rarr; Representative Samples</b>."
    )
    summary_table = Table([[Paragraph(summary_html, callout_text)]], colWidths=[532])
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor("#FFF7ED")),
        ('BOX', (0, 0), (-1, -1), 1, colors.HexColor("#FDBA74")),
        ('TOPPADDING', (0, 0), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 10),
        ('RIGHTPADDING', (0, 0), (-1, -1), 10),
    ]))
    story.append(summary_table)
    story.append(Spacer(1, 10))

    # 3. Plain English Definitions
    story.append(Paragraph("1. The Three Core Entities Explained in Plain English", h1_style))
    
    entities_data = [
        [
            Paragraph("Entity", th_style),
            Paragraph("What It Means (Plain English)", th_style),
            Paragraph("Real Industrial Example (DCRS)", th_style)
        ],
        [
            Paragraph("<b>1. PROJECT</b><br/><font color='#D75D36'>The Relining Campaign</font>", td_style),
            Paragraph("<b>WHO &amp; WHERE the bricks are for.</b><br/>"
                      "A blast furnace or hot blast stove relining contract. A project groups all material deliveries, "
                      "specifications, and lab test reports for a specific steel plant customer asset.", td_style),
            Paragraph("<b>Project P004934</b><br/>"
                      "• Client: <i>JSW Toranagallu</i><br/>"
                      "• Asset: <i>Hot Blast Stove (BFS)</i><br/>"
                      "• Requires ~50,000 bricks over 6 months.", td_style)
        ],
        [
            Paragraph("<b>2. VENDOR</b><br/><font color='#D75D36'>The Brick Manufacturer</font>", td_style),
            Paragraph("<b>WHO makes the bricks.</b><br/>"
                      "The refractory brickworks or kiln company contracted to manufacture bricks to Danieli Corus "
                      "standards. Must be ISO 9001 accredited and approved by Danieli Corus QA before dispatching.", td_style),
            Paragraph("<b>Tata Refractories Limited</b><br/>"
                      "• Code: <i>VEND-TATA</i> (or OCL / TRL)<br/>"
                      "• Plant: <i>Belpahar Kiln Works, Odisha</i><br/>"
                      "• Quality Mgr: <i>Mr. S. K. Sharma</i>", td_style)
        ],
        [
            Paragraph("<b>3. MATERIAL LOT</b><br/><font color='#D75D36'>The Production Batch</font>", td_style),
            Paragraph("<b>WHICH specific firing batch was made.</b><br/>"
                      "A factory cannot fire 50,000 bricks at once. They fire them in distinct production batches called <b>Lots</b>. "
                      "Every lot shares the same raw chemical mixture, kiln firing cycle, and date.", td_style),
            Paragraph("<b>Lot LOT-2026-001 (or Lot 10)</b><br/>"
                      "• Material: <i>Silica SLC (BFS) Checkers</i><br/>"
                      "• Batch Size: <i>5,000 Bricks (450 MT)</i><br/>"
                      "• Fired: <i>February 2023</i>", td_style)
        ],
        [
            Paragraph("<b>4. SAMPLES</b><br/><font color='#D75D36'>Laboratory Test Specimens</font>", td_style),
            Paragraph("<b>The physical bricks tested in the lab.</b><br/>"
                      "The lab cannot crush 5,000 bricks! Instead, a representative sample of <b>5 to 10 bricks</b> is taken "
                      "from that Lot and sent to Danieli Corus lab for destructive density, porosity, and crushing tests.", td_style),
            Paragraph("<b>Sample SMP-2026-001</b><br/>"
                      "• 5 Bricks taken from Lot 10<br/>"
                      "• Tested in Lab-01 (ISO 17025)<br/>"
                      "• If 5 pass &rarr; all 5,000 are approved!", td_style)
        ]
    ]

    ent_table = Table(entities_data, colWidths=[110, 240, 182])
    ent_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), brand_dark),
        ('GRID', (0, 0), (-1, -1), 0.5, border_color),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ('LEFTPADDING', (0, 0), (-1, -1), 6),
        ('RIGHTPADDING', (0, 0), (-1, -1), 6),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, slate_light]),
    ]))
    story.append(ent_table)
    story.append(Spacer(1, 10))

    # 4. How They Are Interrelated
    story.append(Paragraph("2. How Are They Interrelated? (The Industrial Relationship)", h1_style))
    story.append(Paragraph(
        "The relationship is a top-down hierarchy. You cannot have a Lot without a Project, and you cannot have a Lot without a Vendor:",
        body_style
    ))

    hierarchy_box = [
        [
            Paragraph("<b>Level 1: PROJECT (P004934)</b><br/>"
                      "<font color='#64748B'>Client: JSW Steel • Scope: 50,000 Bricks Total</font><br/>"
                      "The umbrella contract. It defines the technical standards (ISO / Procedure R-01) and asset target.", td_style)
        ],
        [
            Paragraph("<b>&darr; supplies bricks to &darr;</b>", ParagraphStyle('Arrow', fontName='Helvetica-Bold', fontSize=8, alignment=1, textColor=brand_orange))
        ],
        [
            Paragraph("<b>Level 2: VENDOR (Tata Refractories Limited [VEND-TATA])</b><br/>"
                      "<font color='#64748B'>Accredited Refractory Manufacturer</font><br/>"
                      "The vendor is assigned to manufacture refractory grades under Project P004934.", td_style)
        ],
        [
            Paragraph("<b>&darr; manufactures in production batches &darr;</b>", ParagraphStyle('Arrow', fontName='Helvetica-Bold', fontSize=8, alignment=1, textColor=brand_orange))
        ],
        [
            Paragraph("<b>Level 3: MATERIAL LOT (LOT-2026-001 / Lot 10)</b><br/>"
                      "<font color='#64748B'>Grade: Silica SLC (BFS) • Quantity: 5,000 Bricks</font><br/>"
                      "A specific production run from the kiln. The entire consignment stands or falls together.", td_style)
        ],
        [
            Paragraph("<b>&darr; representative sample taken for laboratory testing &darr;</b>", ParagraphStyle('Arrow', fontName='Helvetica-Bold', fontSize=8, alignment=1, textColor=brand_orange))
        ],
        [
            Paragraph("<b>Level 4: PHYSICAL SAMPLES &rarr; LAB WORK ORDERS &rarr; RELEASE CERTIFICATE (CRC)</b><br/>"
                      "<font color='#64748B'>Lab tests Bulk Density (&ge; 1.83 g/cm&sup3;), Porosity (&le; 21.0%), and Cold Crushing Strength (&ge; 30.0 MPa)</font><br/>"
                      "<b>Decision:</b> When the 5 sample bricks PASS &rarr; the whole <b>LOT-2026-001 (5,000 bricks)</b> is certified and installed into the stove!", td_style)
        ]
    ]

    hier_table = Table(hierarchy_box, colWidths=[532])
    hier_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (0, 0), colors.HexColor("#EFF6FF")),
        ('BOX', (0, 0), (0, 0), 1, colors.HexColor("#93C5FD")),
        ('BACKGROUND', (0, 2), (0, 2), colors.HexColor("#F0FDF4")),
        ('BOX', (0, 2), (0, 2), 1, colors.HexColor("#86EFAC")),
        ('BACKGROUND', (0, 4), (0, 4), colors.HexColor("#FEF3C7")),
        ('BOX', (0, 4), (0, 4), 1, colors.HexColor("#FCD34D")),
        ('BACKGROUND', (0, 6), (0, 6), colors.HexColor("#F1F5F9")),
        ('BOX', (0, 6), (0, 6), 1, colors.HexColor("#CBD5E1")),
        ('PADDING', (0, 0), (-1, -1), 6),
    ]))
    story.append(hier_table)
    story.append(Spacer(1, 10))

    # Page Break for Step-by-Step Flow
    story.append(PageBreak())

    # 5. Why Does the Lab Work by "Lots"?
    story.append(Paragraph("3. Why Does the Lab Test by 'Lot' Instead of Individual Bricks?", h1_style))
    
    why_text = (
        "<b>1. Batch Acceptance Testing (Statistical Quality Control):</b><br/>"
        "Testing a refractory brick is <b>destructive</b> — to measure Cold Crushing Strength (CCS), a hydraulic press crushes "
        "the brick until it shatters at 30 to 50 MegaPascals (MPa). You cannot crush all 5,000 bricks! "
        "Therefore, ISO/IEC 17025 specifies that a homogeneous batch (a <b>Lot</b>) shares identical physical characteristics. "
        "Crushing 5 representative sample bricks gives 99.7% statistical confidence for the entire 5,000-brick lot.<br/><br/>"
        "<b>2. Complete Failure Traceability (Root Cause Analysis):</b><br/>"
        "If a blast furnace lining experiences premature wear 3 years after installation, engineers can inspect the serial numbers "
        "and immediately query the LIMS: <i>'Who made this brick? What day was it fired? What were its lab test numbers?'</i><br/>"
        "Because of the Lot system, the lab can instantly pull the original SHA-256 sealed test certificate."
    )
    story.append(Paragraph(why_text, body_style))
    story.append(Spacer(1, 8))

    # 6. Step-by-Step Laboratory Workflow
    story.append(Paragraph("4. Step-by-Step System Workflow &amp; The 4 Canonical Roles", h1_style))
    story.append(Paragraph(
        "Per the Danieli Corus Laboratory Software specification, exactly 4 distinct operational roles govern the workflow:",
        body_style
    ))

    roles_data = [
        [
            Paragraph("Workflow Step", th_style),
            Paragraph("System Action", th_style),
            Paragraph("Responsible Role", th_style),
            Paragraph("Status &amp; Deliverable", th_style)
        ],
        [
            Paragraph("<b>Step 1: Campaign Setup</b>", td_style),
            Paragraph("Create Relining Project (e.g. <code>P004934</code>) and link Client Authority (JSW Steel).", td_style),
            Paragraph("<b>Super Admin</b><br/><font color='#64748B' size='7'>Laboratory Director</font>", td_style),
            Paragraph("<font color='#059669'><b>Active Campaign</b></font><br/>Project database entry locked.", td_style)
        ],
        [
            Paragraph("<b>Step 2: Vendor Qualification</b>", td_style),
            Paragraph("Supplier registers via Vendor Portal (`/vendor/register`). QA reviews ISO certification and approves.", td_style),
            Paragraph("<b>Super Admin / QA</b><br/><font color='#64748B' size='7'>Supply Chain Auditor</font>", td_style),
            Paragraph("<font color='#059669'><b>Approved Supplier</b></font><br/>Unlocked for shipment dispatch.", td_style)
        ],
        [
            Paragraph("<b>Step 3: Material Lot Master</b>", td_style),
            Paragraph("Register delivery batch (e.g. <code>LOT-2026-001</code>), refractory grade (Silica SLC), and tonnage.", td_style),
            Paragraph("<b>Super Admin / Clerk</b><br/><font color='#64748B' size='7'>Lot Master Authority</font>", td_style),
            Paragraph("<font color='#059669'><b>Lot Registered</b></font><br/>Ready for dock delivery.", td_style)
        ],
        [
            Paragraph("<b>Step 4: Dock Intake &amp; Barcode</b>", td_style),
            Paragraph("Physical delivery arrives at loading dock. Inspect crate, verify packing list, and scan/print QR barcode.", td_style),
            Paragraph("<b>Sample Clerk</b><br/><font color='#64748B' size='7'>Loading Dock Intake</font>", td_style),
            Paragraph("<font color='#D97706'><b>Received &amp; Tagged</b></font><br/>Assigned Lab Sample ID (e.g. SMP-001).", td_style)
        ],
        [
            Paragraph("<b>Step 5: Work Order Dispatch</b>", td_style),
            Paragraph("Generate testing work orders for Bulk Density, Apparent Porosity, and Cold Crushing Strength.", td_style),
            Paragraph("<b>Sample Clerk / Tech</b><br/><font color='#64748B' size='7'>Bay Dispatcher</font>", td_style),
            Paragraph("<font color='#2563EB'><b>In Testing</b></font><br/>Sent to testing bays (EQ-01 to EQ-15).", td_style)
        ],
        [
            Paragraph("<b>Step 6: Bench Metrology</b>", td_style),
            Paragraph("Technicians enter dry weight, soaked weight, dimensions, and crushing force. Auto-calculates ISO results.", td_style),
            Paragraph("<b>Lab Technician</b><br/><font color='#64748B' size='7'>Bench Metrologist</font>", td_style),
            Paragraph("<font color='#7C3AED'><b>Calculated</b></font><br/>Automatic Pass/Fail tolerance check.", td_style)
        ],
        [
            Paragraph("<b>Step 7: QA Audit &amp; CRC Release</b>", td_style),
            Paragraph("QA evaluates laboratory deviations against Procedure R-01, signs digitally, and releases SHA-256 certificate.", td_style),
            Paragraph("<b>QA Reviewer</b><br/><font color='#64748B' size='7'>Certificate Signatory</font>", td_style),
            Paragraph("<font color='#059669'><b>APPROVED &amp; SEALED</b></font><br/>Official CRC Compliance Certificate issued.", td_style)
        ]
    ]

    roles_table = Table(roles_data, colWidths=[90, 195, 115, 132])
    roles_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), brand_dark),
        ('GRID', (0, 0), (-1, -1), 0.5, border_color),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('LEFTPADDING', (0, 0), (-1, -1), 5),
        ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, slate_light]),
    ]))
    story.append(roles_table)
    story.append(Spacer(1, 12))

    # 7. Summary Footnote Callout
    final_note = (
        "<b>Summary for Client Demonstrations:</b> When explaining the software to clients or stakeholders, emphasize that "
        "Danieli Corus Refractory LIMS is <b>not a generic inventory tool</b> — it is an <b>ISO/IEC 17025 accredited quality gate</b>. "
        "Every brick batch must be backed by an approved Vendor, tied to a client Project, and verified through empirical laboratory destruction "
        "before a single kilogram of refractory is ever laid inside the furnace."
    )
    final_table = Table([[Paragraph(final_note, callout_text)]], colWidths=[532])
    final_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor("#F0FDF4")),
        ('BOX', (0, 0), (-1, -1), 1, colors.HexColor("#86EFAC")),
        ('TOPPADDING', (0, 0), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ('LEFTPADDING', (0, 0), (-1, -1), 10),
        ('RIGHTPADDING', (0, 0), (-1, -1), 10),
    ]))
    story.append(final_table)

    doc.build(story, canvasmaker=NumberedCanvas)
    print(f"PDF successfully generated at: {PDF_PATH}")

if __name__ == "__main__":
    build_pdf()
