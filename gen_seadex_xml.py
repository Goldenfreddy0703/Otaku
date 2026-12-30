"""Writes seadex_select.xml, the window with SeaDex's releases: change this file, not the XML, and run it. Layout after a movie details page: light title bar,
blue panel, poster with the releases listed under it on the left, the show's SeaDex notes and the focused
release's details as label/value rows on the right. Only fonts every skin has (font10-14, font45)."""
import os
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'plugin.video.otaku/resources/skins/Default/1080i/seadex_select.xml')
# releases.moe tag colours (its light theme, Tailwind *-100 background / *-800 text): Best green, Alt red,
# DualAudio blue, other tags purple
BEST, ALT, DUAL, TAG = ('FFDCFCE7', 'FF166534'), ('FFFEE2E2', 'FF991B1B'), ('FFDBEAFE', 'FF1E40AF'), ('FFF3E8FF', 'FF6B21A8')
P = 'Container(1000).ListItem.Property'

def pill(x, y, w, h, colors, text, visible):
    bg, fg = colors
    return f'''
                    <control type="group">
                        <left>{x}</left>
                        <top>{y}</top>
                        <visible>{visible}</visible>
                        <control type="image">
                            <width>{w}</width>
                            <height>{h}</height>
                            <texture border="8">seadex/badge.png</texture>
                            <colordiffuse>{bg}</colordiffuse>
                        </control>
                        <control type="label">
                            <width>{w}</width>
                            <height>{h}</height>
                            <font>font10</font>
                            <align>center</align>
                            <aligny>center</aligny>
                            <textcolor>{fg}</textcolor>
                            <label>[B]{text}[/B]</label>
                        </control>
                    </control>'''

def badge(colors, text, visible):
    """A badge that is as wide as its text: a disabled button in the grouplist."""
    bg, fg = colors
    return f'''
                <control type="button">
                    <width>auto</width>
                    <height>36</height>
                    <enable>false</enable>
                    <visible>{visible}</visible>
                    <font>font10</font>
                    <textoffsetx>12</textoffsetx>
                    <align>center</align>
                    <aligny>center</aligny>
                    <disabledcolor>{fg}</disabledcolor>
                    <texturenofocus border="8" colordiffuse="{bg}">seadex/badge.png</texturenofocus>
                    <texturefocus border="8" colordiffuse="{bg}">seadex/badge.png</texturefocus>
                    <label>[B]{text}[/B]</label>
                </control>'''

def row(label_prop, value, height=44, textbox=False, visible=None, gap=46):
    vis = f'\n                <visible>{visible}</visible>' if visible else ''
    kind = 'textbox' if textbox else 'label'
    return f'''
            <control type="group">
                <width>1060</width>
                <height>{height + gap}</height>{vis}
                <control type="label">
                    <left>620</left>
                    <width>210</width>
                    <height>44</height>
                    <font>font14</font>
                    <textcolor>FFFFFFFF</textcolor>
                    <label>[B]$INFO[Window().Property({label_prop})][/B]</label>
                </control>
                <control type="{kind}">
                    <left>840</left>
                    <top>{'4' if textbox else '0'}</top>
                    <width>840</width>
                    <height>{height}</height>
                    <font>{'font13' if textbox else 'font14'}</font>
                    <textcolor>F2FFFFFF</textcolor>{'''
                    <autoscroll delay="5000" time="3000" repeat="8000">true</autoscroll>''' if textbox else ''}
                    <label>{value}</label>
                </control>
            </control>'''

def layout(tag, focused):
    release = 'String.IsEmpty(ListItem.Property(all))'
    best, alt = 'String.IsEqual(ListItem.Property(best),true)', 'String.IsEqual(ListItem.Property(best),false)'
    dual = 'String.IsEqual(ListItem.Property(dual),true)'
    hl = '''
                    <control type="image">
                        <width>520</width>
                        <height>62</height>
                        <texture>seadex/highlight.png</texture>
                    </control>''' if focused else ''
    return f'''
                <{tag} height="62" width="520">{hl}
                    <control type="group">
                        <visible>{release}</visible>
                        <control type="label">
                            <left>20</left>
                            <width>214</width>
                            <height>62</height>
                            <font>font14</font>
                            <aligny>center</aligny>
                            <textcolor>FFFFFFFF</textcolor>
                            <scroll>{'true' if focused else 'false'}</scroll>
                            <label>$INFO[ListItem.Property(group)]</label>
                        </control>{pill(242, 14, 62, 34, BEST, 'Best', best)}{pill(242, 14, 62, 34, ALT, 'Alt', alt)}{pill(312, 14, 66, 34, DUAL, 'Dual', dual)}
                        <control type="label">
                            <left>384</left>
                            <width>122</width>
                            <height>62</height>
                            <font>font12</font>
                            <align>right</align>
                            <aligny>center</aligny>
                            <textcolor>E6FFFFFF</textcolor>
                            <label>$INFO[ListItem.Property(size_short)]</label>
                        </control>
                    </control>
                    <control type="group">
                        <visible>!{release}</visible>
                        <control type="label">
                            <left>20</left>
                            <width>440</width>
                            <height>62</height>
                            <font>font14</font>
                            <aligny>center</aligny>
                            <textcolor>FFFFFFFF</textcolor>
                            <label>$INFO[ListItem.Label]</label>
                        </control>
                        <control type="label">
                            <left>460</left>
                            <width>40</width>
                            <height>62</height>
                            <font>font14</font>
                            <align>right</align>
                            <aligny>center</aligny>
                            <textcolor>FFFFFFFF</textcolor>
                            <label>[B]›[/B]</label>
                        </control>
                    </control>
                </{tag}>'''

is_release = f'String.IsEmpty({P}(all))'
xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<!-- SeaDex release list (made by gen_seadex_xml.py). -->
<window type="dialog">
    <defaultcontrol always="true">1000</defaultcontrol>
    <controls>
        <control type="image">
            <width>1920</width>
            <height>1080</height>
            <texture background="true">$INFO[Window().Property(item.art.fanart)]</texture>
        </control>
        <control type="image">
            <width>1920</width>
            <height>1080</height>
            <texture>white.png</texture>
            <colordiffuse>C8000000</colordiffuse>
        </control>
        <control type="group">
            <left>100</left>
            <top>40</top>
            <control type="image">
                <left>-2</left>
                <top>-2</top>
                <width>1724</width>
                <height>1004</height>
                <texture>white.png</texture>
                <colordiffuse>FF0E2C5C</colordiffuse>
            </control>
            <control type="image">
                <top>78</top>
                <width>1720</width>
                <height>922</height>
                <texture>seadex/body.png</texture>
            </control>
            <control type="image">
                <width>1720</width>
                <height>78</height>
                <texture>seadex/header.png</texture>
            </control>
            <control type="label">
                <left>30</left>
                <width>1200</width>
                <height>78</height>
                <font>font45</font>
                <aligny>center</aligny>
                <textcolor>FFFFFFFF</textcolor>
                <shadowcolor>40000000</shadowcolor>
                <label>[B]$INFO[Window().Property(item.info.title)][/B]</label>
            </control>
            <control type="label">
                <left>1240</left>
                <width>450</width>
                <height>78</height>
                <font>font13</font>
                <align>right</align>
                <aligny>center</aligny>
                <textcolor>F0FFFFFF</textcolor>
                <label>$INFO[Window().Property(seadex.heading)]</label>
            </control>
            <control type="image">
                <left>560</left>
                <top>78</top>
                <width>3</width>
                <height>922</height>
                <texture>white.png</texture>
                <colordiffuse>FF15427F</colordiffuse>
            </control>

            <control type="image">
                <left>70</left>
                <top>102</top>
                <width>420</width>
                <height>570</height>
                <aspectratio aligny="top">keep</aspectratio>
                <texture background="true">$INFO[Window().Property(item.art.poster)]</texture>
            </control>
            <control type="list" id="1000">
                <left>20</left>
                <top>690</top>
                <width>520</width>
                <height>310</height>
                <orientation>vertical</orientation>
                <scrolltime tween="quadratic">150</scrolltime>{layout('itemlayout', False)}{layout('focusedlayout', True)}
            </control>

            <control type="textbox">
                <left>620</left>
                <top>100</top>
                <width>1060</width>
                <height>236</height>
                <font>font14</font>
                <textcolor>FFFFFFFF</textcolor>
                <autoscroll delay="7000" time="3000" repeat="9000">true</autoscroll>
                <label>$INFO[Window().Property(seadex.notes)]</label>
            </control>

            <control type="group">
                <visible>{is_release}</visible>
                <control type="grouplist">
                    <left>620</left>
                    <top>356</top>
                    <width>1060</width>
                    <height>40</height>
                    <orientation>horizontal</orientation>
                    <itemgap>12</itemgap>
                    <usecontrolcoords>false</usecontrolcoords>
                    <control type="label">
                        <width>auto</width>
                        <height>36</height>
                        <font>font14</font>
                        <aligny>center</aligny>
                        <textcolor>FFFFFFFF</textcolor>
                        <label>$INFO[{P}(info)]</label>
                    </control>{badge(BEST, 'Best', f'String.IsEqual({P}(best),true)')}{badge(ALT, 'Alt', f'String.IsEqual({P}(best),false)')}{badge(DUAL, 'DualAudio', f'String.IsEqual({P}(dual),true)')}{badge(TAG, f'$INFO[{P}(tag1)]', f'!String.IsEmpty({P}(tag1))')}{badge(TAG, f'$INFO[{P}(tag2)]', f'!String.IsEmpty({P}(tag2))')}{badge(TAG, f'$INFO[{P}(tag3)]', f'!String.IsEmpty({P}(tag3))')}
                </control>
                <control type="grouplist">
                    <top>446</top>
                    <width>1720</width>
                    <height>470</height>
                    <orientation>vertical</orientation>
                    <itemgap>0</itemgap>{row('seadex.l_group', f'$INFO[{P}(group)]')}{row('seadex.l_release', f'$INFO[{P}(release)]', height=84, textbox=True, gap=30)}{row('seadex.l_tags', f'$INFO[{P}(taginfo)]', height=164, textbox=True, visible=f'!String.IsEmpty({P}(taginfo))', gap=30)}{row('seadex.l_status', f'$INFO[{P}(status)]')}
                </control>
            </control>
            <control type="textbox">
                <left>620</left>
                <top>440</top>
                <width>1060</width>
                <height>200</height>
                <font>font14</font>
                <textcolor>F2FFFFFF</textcolor>
                <visible>!{is_release}</visible>
                <label>$INFO[Window().Property(seadex.all_text)]</label>
            </control>
            <control type="label">
                <left>620</left>
                <top>930</top>
                <width>1060</width>
                <height>44</height>
                <font>font13</font>
                <textcolor>D8FFFFFF</textcolor>
                <label>$INFO[Window().Property(seadex.footer)]</label>
            </control>
        </control>
    </controls>
</window>
'''
with open(OUT, 'w', encoding='utf-8', newline='\n') as file:
    file.write(xml)
